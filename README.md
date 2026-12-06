# My Planner

A small desktop app that turns a plain-language request into a study timetable.
Type what you need to do today, this week or this month, in English, Arabic or
Hebrew, and an LLM builds and updates your schedule around your own rules.

<img src="docs/screenshot.png" alt="My Planner showing a day timeline with color-coded study blocks" width="320">

## Features

- **Plans from plain language.** "Exam on Thursday, only 2 free hours on Tuesday" becomes a schedule.
- **Remembers your plan.** Every request adjusts the saved plan instead of starting over.
- **Time-scaled day view.** Block height matches duration, with a live "now" line and a week strip for navigation.
- **Track progress.** Tick blocks off; progress shows per day.
- **Your rules.** Subjects, free hours, fixed commitments and study habits are sent with every request.
- **Two AI providers.** Google Gemini (free tier available) or Anthropic Claude, switchable in settings.
- **Export.** Save the plan as an `.ics` file for Google Calendar, Outlook or Apple Calendar.
- **Multilingual.** Right-to-left text is supported; the plan comes back in the language you ask for.
- **Light and dark mode** following the system setting.

## How it works

```
 app window (ui.html, vanilla JS)
        |  fetch, localhost only, per-session token
        v
 planner.py  (Python + keyring)
   - local HTTP server
   - builds the prompt: rules + current plan + request
   - calls Gemini or Claude, asks for strict JSON
   - validates every event (dates, times, categories)
   - saves plan.json / config.json in ./data
```

Design notes:

- **Secure credential storage.** API keys use the operating system credential store through Python keyring; no plaintext storage fallback.
- **Structured output.** The model must return a JSON plan; the server validates each event and
  drops malformed ones. If the reply is unusable, the old plan is kept.
- **Resilience.** Gemini overloads (HTTP 503) and quota limits trigger one retry, then fallback
  to other free Gemini models before showing a plain-language error.
- **Local security.** The server binds to `127.0.0.1`, checks the `Host` header and requires a random
  per-session token, so other websites cannot call it.
- **Windowing.** Opens as a tab-less app window via Chrome or Edge (or `pywebview` if installed).

## Setup

1. Install Python 3.10 or newer, then run `python -m pip install -r requirements.txt`.
   On Linux, configure and unlock an OS Secret Service or KWallet backend; unsupported backends are rejected.
2. Get an API key: [Google AI Studio](https://aistudio.google.com) (free tier available) or
   [Anthropic Console](https://console.anthropic.com) (paid).
3. Run it:
   - Windows: double-click `Start Planner.bat`
   - Mac / Linux: `sh start-planner.sh`
4. Paste your key in settings, write your rules, and make your first request.

## Privacy

- API keys are stored in the OS credential store (or supplied through `GEMINI_API_KEY` / `ANTHROPIC_API_KEY` environment variables). Rules and plans stay in the local `data/` folder, excluded from Git.
- Existing plaintext keys are migrated and verified before their config entries are removed. If migration fails or conflicts with an existing credential, the original file is kept. Old backups may still contain secrets; rotate previously exposed keys.
- OS credential storage does not protect against all programs running as your OS user.
- Requests go directly from your computer to the provider you choose.
- On Gemini's free tier, Google may use submitted content to improve its products. Keep personal
  details out of your rules, or use a paid tier or Claude.

## Tests

Run `python -m unittest -v test_credentials` to test migration and storage with a fake vault (no real keys needed).

## Limitations

- Needs an internet connection and an API key.
- Plans are only as good as the model's output; always glance over them.
- No multi-user sync. One plan per `data/` folder.

## Roadmap

- Drag blocks to reschedule by hand
- Recurring blocks and exam countdowns
- Packaged installer instead of a launcher script

## License

MIT. See [LICENSE](LICENSE).

