## Summary

What changed and why?

## Verification

- [ ] `ruff check glasspane tests`
- [ ] `ruff format --check glasspane tests`
- [ ] `mypy glasspane`
- [ ] `pytest -v -m "not integration"`
- [ ] Relevant integration tests (`pytest -v -m integration`) — note which adapters actually ran
- [ ] No untested adapters claimed as verified in docs or `glasspane doctor`
