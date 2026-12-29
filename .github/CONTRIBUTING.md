# Contributing

## Without writing code

A good bug report helps the most. Use the
[issue forms](https://github.com/maxbanton/hass-deye-cloud/issues/new/choose) and
attach the diagnostics file: credentials, serial numbers and location are removed
from it.

## Pull requests

- Open an issue first for anything bigger than a small fix, so the approach is
  settled before you spend time on it.
- Keep one change per pull request, against `main`.
- Say which inverter model you tried it on. If you could not try it, say that too.
- Add tests for new or changed behaviour. The Deye Cloud is always faked in tests.
- A write sends only what the user changed. Values that stay the same come from
  the inverter at that moment, not from Home Assistant's last state.
- Texts users see go into `strings.json` and `translations/en.json`, the same in both.
- `frontend/tou-card-core.js` is shared with
  [Deye Local](https://github.com/maxbanton/hass-deye-local) and has to stay
  identical in both, so mention it when you change it.
- The integration has to keep working on Home Assistant 2024.12.

## Running the checks

With Python 3.14:

```bash
python3.14 -m venv .venv
source .venv/bin/activate
pip install -r requirements_test.txt pytest-homeassistant
ruff check .
ruff format --check .
pytest
```

CI runs the same checks on the latest Home Assistant and the tests on 2024.12 too.
