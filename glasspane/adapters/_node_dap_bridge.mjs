// Zero-dependency DAP <-> V8 Inspector bridge for Node.js & TypeScript.
// Uses only Node.js built-ins so glasspane works on Node 18+/22+/23+ without
// requiring vscode-js-debug or any npm packages.

import { spawn } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";

// ------------------------------------------------------------ DAP stdio framing

let nextSeq = 1;
let stdinBuf = Buffer.alloc(0);

function sendDap(msg) {
  const payload = { seq: nextSeq++, ...msg };
  const body = Buffer.from(JSON.stringify(payload), "utf8");
  const header = Buffer.from(`Content-Length: ${body.length}\r\n\r\n`, "ascii");
  process.stdout.write(Buffer.concat([header, body]));
}

function sendResponse(req, body = {}, success = true, message = undefined) {
  const resp = {
    type: "response",
    request_seq: req.seq,
    command: req.command,
    success,
  };
  if (message !== undefined) resp.message = message;
  if (success) resp.body = body;
  sendDap(resp);
}

function sendEvent(event, body = {}) {
  sendDap({ type: "event", event, body });
}

process.stdin.on("data", (chunk) => {
  stdinBuf = Buffer.concat([stdinBuf, chunk]);
  while (true) {
    const sep = stdinBuf.indexOf("\r\n\r\n");
    if (sep === -1) return;
    const headerText = stdinBuf.subarray(0, sep).toString("ascii");
    const match = /content-length:\s*(\d+)/i.exec(headerText);
    if (!match) {
      stdinBuf = Buffer.alloc(0);
      return;
    }
    const len = Number(match[1]);
    const end = sep + 4 + len;
    if (stdinBuf.length < end) return;
    const bodyText = stdinBuf.subarray(sep + 4, end).toString("utf8");
    stdinBuf = stdinBuf.subarray(end);
    let msg;
    try {
      msg = JSON.parse(bodyText);
    } catch {
      continue;
    }
    void handleDapMessage(msg).catch((err) => {
      if (msg && msg.type === "request") {
        sendResponse(msg, {}, false, err instanceof Error ? err.message : String(err));
      }
    });
  }
});

// -------------------------------------------------- Minimal RFC 6455 WS client

class LoopbackWsClient {
  constructor(urlStr) {
    this.url = new URL(urlStr);
    this.socket = null;
    this.rawBuf = Buffer.alloc(0);
    this.handshakeDone = false;
    this.closed = false;
    this.fragments = [];
    this.onMessage = null;
    this.onClose = null;
  }

  connect() {
    return new Promise((resolve, reject) => {
      const port = Number(this.url.port || 80);
      const host = this.url.hostname;
      const resource = this.url.pathname + this.url.search;
      const key = crypto.randomBytes(16).toString("base64");
      const sock = net.createConnection({ host, port });
      this.socket = sock;

      const onError = (err) => {
        if (!this.handshakeDone) reject(err);
      };
      sock.once("error", onError);

      sock.on("connect", () => {
        sock.write(
          `GET ${resource} HTTP/1.1\r\n` +
            `Host: ${host}:${port}\r\n` +
            `Upgrade: websocket\r\n` +
            `Connection: Upgrade\r\n` +
            `Sec-WebSocket-Key: ${key}\r\n` +
            `Sec-WebSocket-Version: 13\r\n\r\n`,
        );
      });

      sock.on("data", (chunk) => {
        this.rawBuf = Buffer.concat([this.rawBuf, chunk]);
        if (!this.handshakeDone) {
          const sep = this.rawBuf.indexOf("\r\n\r\n");
          if (sep === -1) return;
          const head = this.rawBuf.subarray(0, sep).toString("ascii");
          this.rawBuf = this.rawBuf.subarray(sep + 4);
          if (!head.startsWith("HTTP/1.1 101")) {
            reject(new Error(`WebSocket upgrade failed: ${head.split("\r\n")[0]}`));
            sock.destroy();
            return;
          }
          this.handshakeDone = true;
          sock.removeListener("error", onError);
          resolve();
        }
        this._parseFrames();
      });

      sock.on("close", () => {
        this.closed = true;
        if (this.onClose) this.onClose();
      });
    });
  }

  _sendFrame(opcode, payloadBuf) {
    if (!this.socket || this.closed) return;
    const len = payloadBuf.length;
    const mask = crypto.randomBytes(4);
    let header;
    if (len < 126) {
      header = Buffer.alloc(6);
      header[0] = 0x80 | opcode;
      header[1] = 0x80 | len;
      mask.copy(header, 2);
    } else if (len < 65536) {
      header = Buffer.alloc(8);
      header[0] = 0x80 | opcode;
      header[1] = 0x80 | 126;
      header.writeUInt16BE(len, 2);
      mask.copy(header, 4);
    } else {
      header = Buffer.alloc(14);
      header[0] = 0x80 | opcode;
      header[1] = 0x80 | 127;
      header.writeBigUInt64BE(BigInt(len), 2);
      mask.copy(header, 10);
    }
    const masked = Buffer.alloc(len);
    for (let i = 0; i < len; i++) {
      masked[i] = payloadBuf[i] ^ mask[i & 3];
    }
    this.socket.write(Buffer.concat([header, masked]));
  }

  sendText(text) {
    this._sendFrame(0x1, Buffer.from(text, "utf8"));
  }

  close() {
    if (this.closed) return;
    this.closed = true;
    try {
      if (this.socket) {
        this._sendFrame(0x8, Buffer.alloc(0));
        this.socket.end();
        this.socket.destroy();
      }
    } catch {
      // ignore
    }
  }

  _parseFrames() {
    while (this.rawBuf.length >= 2) {
      const b0 = this.rawBuf[0];
      const b1 = this.rawBuf[1];
      const fin = (b0 & 0x80) !== 0;
      const opcode = b0 & 0x0f;
      const masked = (b1 & 0x80) !== 0;
      let len = b1 & 0x7f;
      let offset = 2;
      if (len === 126) {
        if (this.rawBuf.length < 4) return;
        len = this.rawBuf.readUInt16BE(2);
        offset = 4;
      } else if (len === 127) {
        if (this.rawBuf.length < 10) return;
        len = Number(this.rawBuf.readBigUInt64BE(2));
        offset = 10;
      }
      const maskLen = masked ? 4 : 0;
      if (this.rawBuf.length < offset + maskLen + len) return;
      let payload = this.rawBuf.subarray(offset + maskLen, offset + maskLen + len);
      if (masked) {
        const mask = this.rawBuf.subarray(offset, offset + 4);
        const unmasked = Buffer.alloc(len);
        for (let i = 0; i < len; i++) unmasked[i] = payload[i] ^ mask[i & 3];
        payload = unmasked;
      }
      this.rawBuf = this.rawBuf.subarray(offset + maskLen + len);

      if (opcode === 0x9) {
        // ping -> pong
        this._sendFrame(0xa, payload);
      } else if (opcode === 0x8) {
        this.close();
        return;
      } else if (opcode === 0x1 || opcode === 0x0) {
        this.fragments.push(payload);
        if (fin) {
          const text = Buffer.concat(this.fragments).toString("utf8");
          this.fragments = [];
          if (this.onMessage) this.onMessage(text);
        }
      }
    }
  }
}

// ------------------------------------------------------------ Bridge state

let child = null;
let ws = null;
let cdpSeq = 1;
const cdpPending = new Map();

let heldLaunchReq = null;
let stopOnEntry = false;
let awaitingInitialBreak = true;
let exiting = false;

const scriptsById = new Map(); // scriptId -> { url, path }
const cdpBreakpointsByFile = new Map(); // canonicalPath -> string[] (cdp breakpointIds)
let nextDapBpId = 1;

let currentCallFrames = [];
const frameIdToIndex = new Map();
let nextFrameId = 1;

const varRefToObjectId = new Map();
let nextVarRef = 1;

let lastException = null;

function cdpSend(method, params = {}) {
  return new Promise((resolve, reject) => {
    if (!ws || ws.closed) {
      reject(new Error(`CDP disconnected before ${method}`));
      return;
    }
    const id = cdpSeq++;
    cdpPending.set(id, { resolve, reject });
    ws.sendText(JSON.stringify({ id, method, params }));
  });
}

function failAllCdp(reason) {
  for (const { reject } of cdpPending.values()) {
    reject(new Error(reason));
  }
  cdpPending.clear();
}

function normalizePath(p) {
  try {
    return fs.realpathSync(p);
  } catch {
    return path.resolve(p);
  }
}

function escapeRegex(str) {
  return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function isUserScriptUrl(url) {
  if (!url || url.startsWith("node:")) return false;
  return url.startsWith("file://") || path.isAbsolute(url);
}

function scriptUrlToPath(url) {
  if (!url || url.startsWith("node:")) return null;
  if (url.startsWith("file://")) {
    try {
      return normalizePath(fileURLToPath(url));
    } catch {
      return null;
    }
  }
  if (path.isAbsolute(url)) {
    return normalizePath(url);
  }
  return null;
}

function isBannerLine(line) {
  const trimmed = line.trim();
  return (
    trimmed.startsWith("Debugger listening on ws://") ||
    trimmed === "For help, see: https://nodejs.org/en/docs/inspector" ||
    trimmed === "Debugger attached." ||
    trimmed === "Waiting for the debugger to disconnect..."
  );
}

function compileLogMessageExpression(logMessage) {
  // Turn "x={x}, y={y}" into a safe JS template literal expression for console.log.
  const parts = [];
  let cursor = 0;
  while (cursor < logMessage.length) {
    const open = logMessage.indexOf("{", cursor);
    if (open === -1) {
      parts.push(JSON.stringify(logMessage.slice(cursor)));
      break;
    }
    const close = logMessage.indexOf("}", open + 1);
    if (close === -1) {
      parts.push(JSON.stringify(logMessage.slice(cursor)));
      break;
    }
    if (open > cursor) {
      parts.push(JSON.stringify(logMessage.slice(cursor, open)));
    }
    const expr = logMessage.slice(open + 1, close).trim();
    if (expr) {
      parts.push(`(${expr})`);
    }
    cursor = close + 1;
  }
  const argExpr = parts.length > 0 ? parts.join(" + ") : '""';
  return `((() => { console.log(${argExpr}); return false; })())`;
}

function formatRemoteObject(obj) {
  if (!obj) return { value: "undefined", type: "undefined", variablesReference: 0 };
  const type = obj.type || "unknown";
  let variablesReference = 0;
  let valueStr;

  if (obj.objectId && (type === "object" || type === "function")) {
    if (obj.subtype === "null") {
      valueStr = "null";
    } else {
      variablesReference = nextVarRef++;
      varRefToObjectId.set(variablesReference, obj.objectId);
      if (obj.preview && Array.isArray(obj.preview.properties)) {
        if (obj.subtype === "array") {
          const items = obj.preview.properties.map((p) => p.value ?? "...");
          valueStr = `[${items.join(", ")}${obj.preview.overflow ? ", ..." : ""}]`;
        } else {
          const entries = obj.preview.properties.map((p) => `${p.name}: ${p.value ?? "..."}`);
          valueStr = `{${entries.join(", ")}${obj.preview.overflow ? ", ..." : ""}}`;
        }
      } else {
        valueStr = obj.description || obj.className || type;
      }
    }
  } else if (Object.prototype.hasOwnProperty.call(obj, "value")) {
    if (type === "string") {
      valueStr = JSON.stringify(obj.value);
    } else {
      valueStr = String(obj.value);
    }
  } else if (obj.unserializableValue !== undefined) {
    valueStr = String(obj.unserializableValue);
  } else if (obj.description !== undefined) {
    valueStr = obj.description;
  } else {
    valueStr = type;
  }

  return { value: valueStr, type: obj.subtype || obj.className || type, variablesReference };
}

function onCdpMessage(rawText) {
  let msg;
  try {
    msg = JSON.parse(rawText);
  } catch {
    return;
  }
  if (typeof msg.id === "number") {
    const entry = cdpPending.get(msg.id);
    if (!entry) return;
    cdpPending.delete(msg.id);
    if (msg.error) {
      entry.reject(new Error(msg.error.message || JSON.stringify(msg.error)));
    } else {
      entry.resolve(msg.result || {});
    }
    return;
  }

  if (msg.method === "Debugger.scriptParsed") {
    const params = msg.params || {};
    const url = params.url || "";
    const filePath = scriptUrlToPath(url);
    scriptsById.set(params.scriptId, { url, path: filePath });
    return;
  }

  if (msg.method === "Debugger.paused") {
    const params = msg.params || {};
    const frames = params.callFrames || [];
    const hitBps = params.hitBreakpoints || [];
    const cdpReason = params.reason || "other";

    if (awaitingInitialBreak) {
      awaitingInitialBreak = false;
      if (!stopOnEntry && hitBps.length === 0) {
        void cdpSend("Debugger.resume").catch(() => {});
        return;
      }
    }

    currentCallFrames = frames;
    frameIdToIndex.clear();
    varRefToObjectId.clear();
    nextVarRef = 1;
    const assignedBase = nextFrameId;
    nextFrameId += frames.length;
    frames.forEach((_, idx) => frameIdToIndex.set(assignedBase + idx, idx));

    let dapReason = "breakpoint";
    let description = undefined;
    if (cdpReason === "exception" || cdpReason === "promiseRejection") {
      dapReason = "exception";
      const data = params.data || {};
      description = data.description || data.value || "Exception thrown";
      lastException = {
        exceptionId: data.className || data.subtype || "Error",
        description: String(description),
        breakMode: cdpReason === "promiseRejection" ? "unhandled" : "always",
        details: {
          message: String(description),
          typeName: data.className || data.type || "Error",
        },
      };
    } else if (stopOnEntry && hitBps.length === 0 && cdpReason === "Break on start") {
      dapReason = "entry";
      lastException = null;
    } else if (cdpReason === "debugCommand" || cdpReason === "other") {
      dapReason = hitBps.length > 0 ? "breakpoint" : "step";
      lastException = null;
    } else {
      dapReason = "breakpoint";
      lastException = null;
    }

    sendEvent("stopped", {
      threadId: 1,
      reason: dapReason,
      ...(description ? { description: String(description) } : {}),
      allThreadsStopped: true,
    });
    return;
  }

  if (msg.method === "Debugger.resumed") {
    currentCallFrames = [];
    frameIdToIndex.clear();
    sendEvent("continued", { threadId: 1, allThreadsContinued: true });
  }
}

function tsFlagsForCurrentNode(program) {
  const ext = path.extname(program).toLowerCase();
  if (ext !== ".ts" && ext !== ".mts" && ext !== ".cts") return [];
  const [majorStr, minorStr] = process.versions.node.split(".");
  const major = Number(majorStr);
  const minor = Number(minorStr);
  if (major > 23 || (major === 23 && minor >= 6)) {
    return [];
  }
  if ((major === 22 && minor >= 6) || (major === 23 && minor < 6)) {
    return ["--experimental-strip-types", "--no-warnings=ExperimentalWarning"];
  }
  throw new Error(
    `Node.js ${process.versions.node} does not support running TypeScript directly (requires >= 22.6)`,
  );
}

async function handleLaunch(req) {
  const args = req.arguments || {};
  const program = args.program;
  if (!program) {
    sendResponse(req, {}, false, "Missing `program` argument");
    return;
  }
  const tsFlags = tsFlagsForCurrentNode(program);
  stopOnEntry = Boolean(args.stopOnEntry);
  awaitingInitialBreak = true;
  heldLaunchReq = req;

  const spawnArgs = [
    "--inspect-brk=127.0.0.1:0",
    ...tsFlags,
    program,
    ...(Array.isArray(args.args) ? args.args : []),
  ];
  const cwd = args.cwd || path.dirname(path.resolve(program));
  const env = args.env ? { ...process.env, ...args.env } : process.env;

  child = spawn(process.execPath, spawnArgs, {
    cwd,
    env,
    stdio: ["ignore", "pipe", "pipe"],
  });

  const wsUrl = await new Promise((resolve, reject) => {
    let stderrBuf = "";
    let resolved = false;
    const timer = setTimeout(() => {
      if (!resolved) {
        resolved = true;
        reject(new Error(`Timed out waiting for Node inspector URL. stderr: ${stderrBuf}`));
      }
    }, 10000);

    child.stderr.on("data", (chunk) => {
      const text = chunk.toString("utf8");
      if (!resolved) {
        stderrBuf += text;
        const m = /Debugger listening on (ws:\/\/127\.0\.0\.1:\d+\/\S+)/.exec(stderrBuf);
        if (m) {
          resolved = true;
          clearTimeout(timer);
          resolve(m[1]);
        }
      }
      for (const line of text.split(/(?<=\n)/)) {
        if (line.trim() === "Waiting for the debugger to disconnect...") {
          // Allow Node to exit cleanly once the script has finished running.
          if (ws) ws.close();
          continue;
        }
        if (!isBannerLine(line) && line.length > 0) {
          sendEvent("output", { category: "stderr", output: line });
        }
      }
    });

    child.stdout.on("data", (chunk) => {
      sendEvent("output", { category: "stdout", output: chunk.toString("utf8") });
    });

    child.on("error", (err) => {
      if (!resolved) {
        resolved = true;
        clearTimeout(timer);
        reject(err);
      }
    });

    child.on("exit", (code, signal) => {
      if (!resolved) {
        resolved = true;
        clearTimeout(timer);
        reject(
          new Error(
            `Node process exited before inspector attached (code=${code}, signal=${signal}): ${stderrBuf}`,
          ),
        );
      }
      if (!exiting) {
        exiting = true;
        failAllCdp("target exited");
        if (ws) ws.close();
        sendEvent("exited", { exitCode: typeof code === "number" ? code : 1 });
        sendEvent("terminated", {});
        setTimeout(() => process.exit(0), 50);
      }
    });
  });

  ws = new LoopbackWsClient(wsUrl);
  ws.onMessage = onCdpMessage;
  ws.onClose = () => failAllCdp("V8 inspector WebSocket closed");
  await ws.connect();
  await cdpSend("Debugger.enable");
  await cdpSend("Runtime.enable");
  sendEvent("initialized", {});
}

// --------------------------------------------------------- DAP request router

async function handleDapMessage(msg) {
  if (!msg || msg.type !== "request") return;
  const cmd = msg.command;
  const args = msg.arguments || {};

  if (cmd === "initialize") {
    sendResponse(msg, {
      supportsConfigurationDoneRequest: true,
      supportsConditionalBreakpoints: true,
      supportsHitConditionalBreakpoints: false,
      supportsLogPoints: true,
      supportsExceptionInfoRequest: true,
      exceptionBreakpointFilters: [
        { filter: "uncaught", label: "Uncaught Exceptions", default: false },
        { filter: "raised", label: "All Exceptions", default: false },
      ],
    });
    return;
  }

  if (cmd === "launch") {
    await handleLaunch(msg);
    return;
  }

  if (cmd === "setBreakpoints") {
    const srcPath = args.source && args.source.path ? normalizePath(args.source.path) : "";
    const previous = cdpBreakpointsByFile.get(srcPath) || [];
    for (const bpId of previous) {
      await cdpSend("Debugger.removeBreakpoint", { breakpointId: bpId }).catch(() => {});
    }
    const requested = Array.isArray(args.breakpoints) ? args.breakpoints : [];
    const newIds = [];
    const verified = [];
    const urlRegex = `^(file://)?${escapeRegex(srcPath)}$`;

    for (const bp of requested) {
      const lineNum = Number(bp.line || 1);
      let condition;
      if (bp.logMessage) {
        const logExpr = compileLogMessageExpression(String(bp.logMessage));
        condition = bp.condition ? `((${bp.condition}) && ${logExpr})` : logExpr;
      } else if (bp.condition) {
        condition = String(bp.condition);
      }
      const params = {
        urlRegex,
        lineNumber: Math.max(0, lineNum - 1),
        columnNumber: 0,
      };
      if (condition) params.condition = condition;
      const res = await cdpSend("Debugger.setBreakpointByUrl", params);
      if (res.breakpointId) newIds.push(res.breakpointId);
      const loc = Array.isArray(res.locations) && res.locations.length > 0 ? res.locations[0] : null;
      verified.push({
        id: nextDapBpId++,
        verified: true,
        line: loc ? loc.lineNumber + 1 : lineNum,
        source: { path: srcPath },
      });
    }
    cdpBreakpointsByFile.set(srcPath, newIds);
    sendResponse(msg, { breakpoints: verified });
    return;
  }

  if (cmd === "setExceptionBreakpoints") {
    const filters = Array.isArray(args.filters) ? args.filters : [];
    let state = "none";
    if (filters.includes("raised") || filters.includes("all")) {
      state = "all";
    } else if (filters.includes("uncaught")) {
      state = "uncaught";
    }
    await cdpSend("Debugger.setPauseOnExceptions", { state });
    sendResponse(msg, { breakpoints: filters.map(() => ({ verified: true })) });
    return;
  }

  if (cmd === "configurationDone") {
    sendResponse(msg, {});
    if (heldLaunchReq) {
      const lreq = heldLaunchReq;
      heldLaunchReq = null;
      sendResponse(lreq, {});
    }
    await cdpSend("Runtime.runIfWaitingForDebugger").catch(() => {});
    return;
  }

  if (cmd === "threads") {
    sendResponse(msg, { threads: [{ id: 1, name: "main" }] });
    return;
  }

  if (cmd === "stackTrace") {
    const frames = currentCallFrames.map((cf, idx) => {
      const scriptInfo = scriptsById.get(cf.location.scriptId) || {};
      const url = cf.url || scriptInfo.url || "";
      const filePath = scriptInfo.path || scriptUrlToPath(url) || url;
      const isInternal = !isUserScriptUrl(url);
      const frameId = [...frameIdToIndex.entries()].find(([, i]) => i === idx)?.[0] ?? idx + 1;
      return {
        id: frameId,
        name: cf.functionName || "<anonymous>",
        line: (cf.location.lineNumber || 0) + 1,
        column: (cf.location.columnNumber || 0) + 1,
        source: filePath ? { path: filePath, name: path.basename(filePath) } : undefined,
        presentationHint: isInternal ? "subtle" : "normal",
      };
    });
    sendResponse(msg, { stackFrames: frames, totalFrames: frames.length });
    return;
  }

  if (cmd === "scopes") {
    const idx = frameIdToIndex.get(args.frameId);
    const cf = idx !== undefined ? currentCallFrames[idx] : currentCallFrames[0];
    if (!cf) {
      sendResponse(msg, { scopes: [] });
      return;
    }
    const scopes = (cf.scopeChain || []).map((sc) => {
      const ref = sc.object && sc.object.objectId ? nextVarRef++ : 0;
      if (ref) varRefToObjectId.set(ref, sc.object.objectId);
      const nameMap = {
        local: "Local",
        closure: "Closure",
        block: "Block",
        script: "Script",
        module: "Module",
        global: "Global",
        catch: "Catch",
        with: "With",
      };
      return {
        name: nameMap[sc.type] || sc.name || sc.type,
        variablesReference: ref,
        expensive: sc.type === "global",
      };
    });
    sendResponse(msg, { scopes });
    return;
  }

  if (cmd === "variables") {
    const objectId = varRefToObjectId.get(args.variablesReference);
    if (!objectId) {
      sendResponse(msg, { variables: [] });
      return;
    }
    const res = await cdpSend("Runtime.getProperties", {
      objectId,
      ownProperties: true,
      generatePreview: true,
    });
    const variables = (res.result || [])
      .filter((p) => p.enumerable !== false || p.value?.type !== "function")
      .map((p) => {
        const formatted = formatRemoteObject(p.value);
        return {
          name: p.name,
          value: formatted.value,
          type: formatted.type,
          variablesReference: formatted.variablesReference,
        };
      });
    sendResponse(msg, { variables });
    return;
  }

  if (cmd === "evaluate") {
    const idx = frameIdToIndex.get(args.frameId);
    const cf = idx !== undefined ? currentCallFrames[idx] : currentCallFrames[0];
    if (!cf) {
      sendResponse(msg, {}, false, "No active call frame for evaluate");
      return;
    }
    const res = await cdpSend("Debugger.evaluateOnCallFrame", {
      callFrameId: cf.callFrameId,
      expression: String(args.expression || ""),
      returnByValue: false,
      generatePreview: true,
    });
    if (res.exceptionDetails) {
      const msgText =
        res.exceptionDetails.exception?.description ||
        res.exceptionDetails.text ||
        "Evaluation error";
      sendResponse(msg, {}, false, msgText);
      return;
    }
    const formatted = formatRemoteObject(res.result);
    sendResponse(msg, {
      result: formatted.value,
      type: formatted.type,
      variablesReference: formatted.variablesReference,
    });
    return;
  }

  if (cmd === "exceptionInfo") {
    sendResponse(
      msg,
      lastException || { exceptionId: "Error", description: "", breakMode: "unhandled" },
    );
    return;
  }

  if (cmd === "continue") {
    await cdpSend("Debugger.resume");
    sendResponse(msg, { allThreadsContinued: true });
    return;
  }

  if (cmd === "next") {
    await cdpSend("Debugger.stepOver");
    sendResponse(msg, {});
    return;
  }

  if (cmd === "stepIn") {
    await cdpSend("Debugger.stepInto");
    sendResponse(msg, {});
    return;
  }

  if (cmd === "stepOut") {
    await cdpSend("Debugger.stepOut");
    sendResponse(msg, {});
    return;
  }

  if (cmd === "pause") {
    await cdpSend("Debugger.pause");
    sendResponse(msg, {});
    return;
  }

  if (cmd === "disconnect") {
    exiting = true;
    sendResponse(msg, {});
    const shouldKill = args.terminateDebuggee !== false;
    if (ws) ws.close();
    if (shouldKill && child && child.exitCode === null) {
      try {
        child.kill("SIGTERM");
      } catch {
        // ignore
      }
    }
    setTimeout(() => process.exit(0), 20);
    return;
  }

  sendResponse(msg, {}, false, `Unsupported DAP command: ${cmd}`);
}
