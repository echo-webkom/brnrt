import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import anthropic
import requests
from dotenv import load_dotenv
from fishaudio import FishAudio
from fishaudio.types import TTSConfig

load_dotenv()

REPOSITORIES = [
    {"owner": "echo-webkom", "repo": "echo-web-mono"},
    {"owner": "echo-webkom", "repo": "verv.echo.uib.no"},
    {"owner": "echo-webkom", "repo": "echo-screen"},
    {"owner": "echo-webkom", "repo": "webkom-dashboard"},
    {"owner": "echo-webkom", "repo": "vaffelbot"},
]

OUTPUT_FILE = "manuscript.txt"
AUDIO_OUTPUT_FILE = "episode.mp3"
MODEL = "claude-haiku-4-5-20251001"
PETER_VOICE = "d75c270eaee14c8aa1e9e980cc37cf1b"
BRIAN_VOICE = "df7b23b4d67c4340be1170ae6cbc2913"
STEWIE_VOICE = "e91c4f5974f149478a35affe820d02ac"

VOICE_MAP = {
    "PETER": PETER_VOICE,
    "BRIAN": BRIAN_VOICE,
    "STEWIE": STEWIE_VOICE,
}

SYSTEM_PROMPT = """You are a comedy writer generating a Family Guy-style TV dialog script.

## Characters

PETER — rambling, enthusiastic, makes absurd analogies, misunderstands technical things but rolls with it. He opens and closes every segment. He calls repos by short nicknames (e.g. "echo-web", "the screen thing", "the bot").

BRIAN — slightly condescending, corrects Peter with accurate technical explanations, fancies himself an intellectual. He gets one correction moment per repo.

STEWIE — contemptuous, dry, delivers devastating one-liners. Occasionally impressed against his will. He reacts to the most absurd things Peter says.

## Exact line format

Every single line of dialog MUST follow this format — no exceptions:

CHARACTER
(emotion) Dialog text here.

Rules:
- CHARACTER must be one of: PETER, BRIAN, STEWIE (all caps, on its own line)
- (emotion) must be one of the allowed tags for that character (see below), in parentheses, immediately followed by the dialog on the same line
- One emotion tag per line. Never stack tags. Never use tags not listed below.
- No stage directions, no scene headings, no blank lines between a CHARACTER line and its dialog line

## Allowed emotion tags

PETER: (excited), (confident), (confused), (proud), (satisfied)
BRIAN: (calm), (sarcastic), (confident), (embarrassed)
STEWIE: (disdainful), (contemptuous), (indifferent), (resigned), (bored)

## Length and pacing

Write exactly 65–80 lines of dialog (each CHARACTER + dialog pair = 2 lines, so 33–40 exchanges).
This must run approximately 3 minutes when read aloud at a natural pace.

PETER delivers the first line and the last line.
Each active repository must be mentioned at least once.
Brian makes one technical correction per repository.
Stewie delivers at least one one-liner per repository.

## Coverage

Focus on the most interesting commits: new features, notable fixes, significant refactors.
Skip trivial changes unless they're funny.
Peter describes things using absurd real-world analogies (e.g. a database migration is "like moving your beer to a different fridge").

## Output

Output the dialog and nothing else. No title, no header, no intro text, no closing notes. Start directly with the first CHARACTER line."""


def parse_since(since_str: str) -> datetime:
    since_str = since_str.strip().lower()
    match = re.match(r"(\d+)\s+week(?:s)?\s+ago", since_str)
    if match:
        return datetime.now(timezone.utc) - timedelta(weeks=int(match.group(1)))
    match = re.match(r"(\d+)\s+day(?:s)?\s+ago", since_str)
    if match:
        return datetime.now(timezone.utc) - timedelta(days=int(match.group(1)))
    raise ValueError(
        f"Cannot parse --since value: '{since_str}'. Use e.g. '1 week ago' or '3 days ago'."
    )


def fetch_commits(owner: str, repo: str, since_iso: str, headers: dict) -> list[dict]:
    url = f"https://api.github.com/repos/{owner}/{repo}/commits"
    params = {"since": since_iso, "per_page": 100}
    resp = requests.get(url, headers=headers, params=params, timeout=20)
    if resp.status_code == 403 and resp.headers.get("X-RateLimit-Remaining") == "0":
        print("GitHub API rate limit exceeded.", file=sys.stderr)
        sys.exit(1)
    if resp.status_code != 200:
        print(
            f"Warning: could not fetch commits for {owner}/{repo} (HTTP {resp.status_code}), skipping.",
            file=sys.stderr,
        )
        return []
    commits = resp.json()
    # filter out merge commits
    return [c for c in commits if not c["commit"]["message"].startswith("Merge")]


def fetch_commit_detail(owner: str, repo: str, sha: str, headers: dict) -> dict:
    url = f"https://api.github.com/repos/{owner}/{repo}/commits/{sha}"
    resp = requests.get(url, headers=headers, timeout=20)
    if resp.status_code != 200:
        return {"stats": {"additions": 0, "deletions": 0}, "files": []}
    return resp.json()


def build_repo_summary(
    owner: str, repo: str, commits: list[dict], headers: dict
) -> str:
    lines = [f"## {repo} ({len(commits)} commits)"]
    for commit in commits[:10]:
        sha = commit["sha"]
        message = commit["commit"]["message"].splitlines()[0]
        author = commit["commit"]["author"]["name"]
        detail = fetch_commit_detail(owner, repo, sha, headers)
        additions = detail.get("stats", {}).get("additions", 0)
        deletions = detail.get("stats", {}).get("deletions", 0)
        files = [f["filename"] for f in detail.get("files", [])[:5]]
        file_str = ", ".join(files) if files else "no files"
        lines.append(f"- {message} [{author}, +{additions}/-{deletions}, {file_str}]")
    return "\n".join(lines)


def build_user_prompt(repo_summaries: dict[str, str]) -> str:
    blocks = "\n\n".join(repo_summaries.values())
    return (
        "Generate a Family Guy dialog covering this week's git activity across the following repositories.\n\n"
        + blocks
        + "\n\nThe dialog should flow naturally from one repo to the next. "
        + "Cover the most interesting changes — features and notable fixes over trivial tweaks."
    )


def generate_dialog(repo_summaries: dict[str, str], client: anthropic.Anthropic) -> str:
    response = client.messages.create(
        model=MODEL,
        max_tokens=4096,
        system=[
            {
                "type": "text",
                "text": SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        messages=[
            {
                "role": "user",
                "content": build_user_prompt(repo_summaries),
            }
        ],
    )
    return response.content[0].text  # pyright: ignore[reportAttributeAccessIssue]


def parse_manuscript(text: str) -> list[tuple[str, str]]:
    lines = text.strip().splitlines()
    result = []
    i = 0
    while i < len(lines):
        character = lines[i].strip()
        if character in VOICE_MAP and i + 1 < len(lines):
            dialog = lines[i + 1].strip()
            result.append((VOICE_MAP[character], dialog))
            i += 2
        else:
            i += 1
    return result


def generate_audio(segments: list[tuple[str, str]], fish_key: str) -> None:
    client = FishAudio(api_key=fish_key)
    configs = {
        voice_id: TTSConfig(reference_id=voice_id, format="mp3", latency="balanced")
        for voice_id in {v for v, _ in segments}
    }
    audio_chunks = []
    for i, (voice_id, dialog) in enumerate(segments, 1):
        print(f"  TTS line {i}/{len(segments)}...")
        audio = client.tts.convert(text=dialog, config=configs[voice_id])
        audio_chunks.append(audio)
    with open(AUDIO_OUTPUT_FILE, "wb") as f:
        for chunk in audio_chunks:
            f.write(chunk)


def save_output(dialog: str) -> None:
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write(dialog)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate a Family Guy-style weekly git summary."
    )
    parser.add_argument(
        "--since", default="1 week ago", help="How far back to look (e.g. '1 week ago')"
    )
    parser.add_argument("--no-tts", action="store_true", help="Skip audio generation")
    args = parser.parse_args()

    github_token = os.environ.get("GITHUB_TOKEN")
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY")
    fish_key = os.environ.get("FISH_AUDIO_API_KEY")
    missing = [
        name
        for name, val in [
            ("GITHUB_TOKEN", github_token),
            ("ANTHROPIC_API_KEY", anthropic_key),
            ("FISH_AUDIO_API_KEY", fish_key),
        ]
        if not val and not (name == "FISH_AUDIO_API_KEY" and args.no_tts)
    ]
    if missing:
        print(
            f"Error: missing required environment variables: {', '.join(missing)}",
            file=sys.stderr,
        )
        sys.exit(1)

    since_dt = parse_since(args.since)
    since_iso = since_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    github_headers = {
        "Authorization": f"Bearer {github_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2026-03-10",
    }

    repo_summaries: dict[str, str] = {}
    for r in REPOSITORIES:
        owner, repo = r["owner"], r["repo"]
        print(f"Fetching {owner}/{repo}...")
        commits = fetch_commits(owner, repo, since_iso, github_headers)
        if not commits:
            print("  No activity, skipping.")
            continue
        print(f"  {len(commits)} commit(s) found.")
        repo_summaries[repo] = build_repo_summary(owner, repo, commits, github_headers)

    if not repo_summaries:
        print("No activity across any repositories in the given time window.")
        sys.exit(0)

    print(f"\nGenerating dialog for {len(repo_summaries)} active repo(s)...")
    client = anthropic.Anthropic(api_key=anthropic_key)
    dialog = generate_dialog(repo_summaries, client)

    save_output(dialog)
    print(f"Saved to {OUTPUT_FILE}")

    if not args.no_tts:
        print("\nGenerating audio...")
        segments = parse_manuscript(dialog)
        generate_audio(segments, fish_key)  # pyright: ignore[reportArgumentType]
        print(f"Audio saved to {AUDIO_OUTPUT_FILE}")


if __name__ == "__main__":
    main()
