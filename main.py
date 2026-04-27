import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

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
VIDEO_OUTPUT_FILE = "episode.mp4"
MODEL = "claude-haiku-4-5-20251001"
PETER_VOICE = "d75c270eaee14c8aa1e9e980cc37cf1b"
BRIAN_VOICE = "df7b23b4d67c4340be1170ae6cbc2913"
STEWIE_VOICE = "e91c4f5974f149478a35affe820d02ac"

VOICE_MAP = {
    "PETER": PETER_VOICE,
    "BRIAN": BRIAN_VOICE,
    "STEWIE": STEWIE_VOICE,
}
VOICE_TO_CHAR = {v: k.lower() for k, v in VOICE_MAP.items()}

CHARACTERS_DIR = Path(__file__).parent / "characters"
VIDEO_SIZE = (1080, 1920)
CHAR_WIDTH = 480
TALKING_INTERVAL = 0.15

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


def fetch_commits(
    owner: str, repo: str, since_iso: str, headers: dict[str, str]
) -> list[Any]:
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


def fetch_commit_detail(
    owner: str, repo: str, sha: str, headers: dict[str, str]
) -> Any:
    url = f"https://api.github.com/repos/{owner}/{repo}/commits/{sha}"
    resp = requests.get(url, headers=headers, timeout=20)
    if resp.status_code != 200:
        return {"stats": {"additions": 0, "deletions": 0}, "files": []}
    return resp.json()


def build_repo_summary(
    owner: str, repo: str, commits: list[Any], headers: dict[str, str]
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


def generate_audio(segments: list[tuple[str, str]], fish_key: str) -> list[float]:
    from mutagen.mp3 import MP3

    client = FishAudio(api_key=fish_key)
    configs = {
        voice_id: TTSConfig(reference_id=voice_id, format="mp3", latency="balanced")
        for voice_id in {v for v, _ in segments}
    }
    audio_chunks: list[bytes] = []
    durations: list[float] = []
    for i, (voice_id, dialog) in enumerate(segments, 1):
        print(f"  TTS line {i}/{len(segments)}...")
        audio = client.tts.convert(text=dialog, config=configs[voice_id])
        audio_chunks.append(audio)
        durations.append(MP3(BytesIO(audio)).info.length)
    with open(AUDIO_OUTPUT_FILE, "wb") as f:
        for chunk in audio_chunks:
            f.write(chunk)
    return durations


def generate_video(
    segments: list[tuple[str, str]],
    durations: list[float],
    background_path: str,
) -> None:
    import json
    import random
    import shutil
    import subprocess
    import tempfile
    from collections import Counter

    from PIL import Image

    W, H = VIDEO_SIZE
    total_duration = sum(durations)
    n_segments = len(segments)
    print(f"  Duration: {total_duration:.1f}s across {n_segments} dialog lines")

    # Pick a random segment of the background video
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            background_path,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    bg_duration = float(json.loads(probe.stdout)["format"]["duration"])
    bg_start = random.uniform(0, max(0.0, bg_duration - total_duration))
    print(f"  Using {Path(background_path).name} from {bg_start:.1f}s")

    tmp_dir = Path(tempfile.mkdtemp())
    try:
        # Pre-render each character as an 8-frame looping MOV with alpha
        # (4 frames talking + 4 frames still at 8 fps = 1s loop)
        unique_chars = sorted({VOICE_TO_CHAR[v] for v, _ in segments})
        char_movs: dict[str, Path] = {}
        print("  Rendering character animation loops...")
        for char in unique_chars:
            print(f"    {char}")
            still = Image.open(CHARACTERS_DIR / f"{char}_still.png").convert("RGBA")
            talking = Image.open(CHARACTERS_DIR / f"{char}_talking.png").convert("RGBA")
            char_h = int(CHAR_WIDTH * still.height / still.width)
            still = still.resize((CHAR_WIDTH, char_h), Image.Resampling.LANCZOS)
            talking = talking.resize((CHAR_WIDTH, char_h), Image.Resampling.LANCZOS)
            for i, frame in enumerate([talking] * 4 + [still] * 4):
                frame.save(tmp_dir / f"{char}_{i:04d}.png")
            mov = tmp_dir / f"{char}.mov"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-framerate",
                    "8",
                    "-i",
                    str(tmp_dir / f"{char}_%04d.png"),
                    "-c:v",
                    "png",
                    "-pix_fmt",
                    "rgba",
                    str(mov),
                ],
                check=True,
                capture_output=True,
            )
            char_movs[char] = mov

        # Build ffmpeg filter complex
        # Inputs: [0]=background, [1..N]=character MOVs, [N+1]=episode.mp3
        char_list = unique_chars
        char_to_inp = {char: i + 1 for i, char in enumerate(char_list)}
        audio_inp = len(char_list) + 1
        char_counts: Counter[str] = Counter(VOICE_TO_CHAR[v] for v, _ in segments)

        filter_parts: list[str] = []

        # Scale background to output size
        filter_parts.append(f"[0:v]scale={W}:{H}[bg]")

        # Loop each character MOV infinitely, scale to CHAR_WIDTH, then split into
        # as many copies as that character has speaking segments
        char_labels: dict[str, list[str]] = {}
        for char in char_list:
            inp = char_to_inp[char]
            n = char_counts[char]
            # loop=-1 = infinite, size=8 = 8-frame loop, start=0
            filter_parts.append(
                f"[{inp}:v]loop=-1:size=8:start=0,scale={CHAR_WIDTH}:-2[{char}_s]"
            )
            if n == 1:
                char_labels[char] = [f"{char}_s"]
            else:
                labels = [f"{char}_{j}" for j in range(n)]
                filter_parts.append(
                    f"[{char}_s]split={n}" + "".join(f"[{l}]" for l in labels)
                )
                char_labels[char] = labels

        # Chain one overlay per segment with time-gated enable and wobble
        char_usage: dict[str, int] = {char: 0 for char in char_list}
        current = "bg"
        t = 0.0
        for seg_idx, ((voice_id, _), duration) in enumerate(zip(segments, durations)):
            char = VOICE_TO_CHAR[voice_id]
            j = char_usage[char]
            char_usage[char] += 1
            label = char_labels[char][j]
            t_end = t + duration
            x = f"({W}-w)/2+8*sin(4*t)"
            y = f"{H}-h-80+4*sin(5*t)"
            enable = f"between(t,{t:.3f},{t_end:.3f})"
            out = f"v{seg_idx}"
            filter_parts.append(
                f"[{current}][{label}]overlay=x='{x}':y='{y}':enable='{enable}'[{out}]"
            )
            current = out
            t = t_end

        filter_complex = ";".join(filter_parts)

        # Assemble and run ffmpeg with VideoToolbox hardware encoding
        print("  Encoding (hardware accelerated)...")
        cmd: list[str] = ["ffmpeg", "-y"]
        cmd += [
            "-ss",
            f"{bg_start:.3f}",
            "-t",
            f"{total_duration:.3f}",
            "-i",
            background_path,
        ]
        for char in char_list:
            cmd += ["-i", str(char_movs[char])]
        cmd += ["-i", AUDIO_OUTPUT_FILE]
        cmd += [
            "-filter_complex",
            filter_complex,
            "-map",
            f"[{current}]",
            "-map",
            f"{audio_inp}:a",
            "-c:v",
            "h264_videotoolbox",
            "-c:a",
            "aac",
            "-t",
            f"{total_duration:.3f}",
            VIDEO_OUTPUT_FILE,
        ]
        subprocess.run(cmd, check=True)

    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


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
    parser.add_argument(
        "--background",
        default=None,
        help="Path to background video/image for the episode (skips video if omitted)",
    )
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
        durations = generate_audio(segments, fish_key)  # pyright: ignore[reportArgumentType]
        print(f"Audio saved to {AUDIO_OUTPUT_FILE}")

        if args.background:
            print("\nGenerating video...")
            generate_video(segments, durations, args.background)
            print(f"Video saved to {VIDEO_OUTPUT_FILE}")
        else:
            print("Tip: pass --background <file> to also generate a video.")


if __name__ == "__main__":
    main()
