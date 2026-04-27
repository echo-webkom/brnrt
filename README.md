# Brainrot Summary

Genererer en oppsummering av hva som har skjedd i Webkom den siste uken, med en twist.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

```bash
cp .env.example .env
```

Fyll ut verdiene

- `GITHUB_TOKEN` - er for å få tilgang til private repoer.
- `ANTHROPIC_TOKEN` - for å generere manuscriptet.
- `FISH_AUDIO_API_KEY` - for å generere TTS

## Hvordan bruke?

```bash
python main.py
```

Om du ønsker å endre på antall dager den sjekker:

```bash
python main.py --since "2 weeks ago"
python main.py --since "3 days ago"
```

Du kan bruke flagget `--no-tts` for å bare generere manuscriptet.

Output lagres i `manuscript.txt`.
