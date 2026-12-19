## Summary

<!-- Describe what this pull request changes and why. -->

## Type of Change

- [ ] Bug fix
- [ ] New feature / module
- [ ] Hardware / ESP32 firmware update
- [ ] Documentation / Linux installer update

## Safety & Quality Checklist

- [ ] `AI` still cannot write motors directly; commands pass `Controller -> SafetyGate -> Protocol -> ESP32`
- [ ] Added/updated unit tests (`pytest`)
- [ ] Verified linter cleanliness (`ruff check robot/app robot/tests`)
- [ ] Confirmed zero `.env` secrets, API keys, LAN credentials, or personal face images included
