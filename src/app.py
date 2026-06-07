"""
Heardle-style personalised music guessing game.
Uses Spotify Web API for playlist data and yt-dlp for audio.
Run with: python app.py
"""

from __future__ import annotations

import json
import os
import random
import re
import subprocess
import unicodedata
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent / ".env")  # always loads from app.py's directory

import requests
from flask import (
    Flask,
    Response,
    jsonify,
    render_template,
    request,
    send_file,
    session,
    redirect,
    url_for,
)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

SPOTIFY_CLIENT_ID: str = os.environ.get("SPOTIFY_CLIENT_ID", "")
SPOTIFY_CLIENT_SECRET: str = os.environ.get("SPOTIFY_CLIENT_SECRET", "")
AUDIO_CACHE_DIR: Path = Path(__file__).parent / "audio_cache"
AUDIO_CACHE_DIR.mkdir(exist_ok=True)

# Server-side game state storage: { session_id -> GameState dict }
# Fine for single-user / local use. For multi-user production, swap for Redis.
GAME_STORE: dict[str, dict[str, Any]] = {}

GUESS_INTERVALS: list[float] = [0.1, 0.5, 2.0, 4.0, 8.0, 16.0]
MAX_DURATION: float = 16.0

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", "dev-secret-change-in-prod")


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class Track:
    id: str
    name: str
    artists: list[str]
    display: str  # "Artist1, Artist2 – Song Name"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GameState:
    playlist: list[dict[str, Any]]
    current_track: dict[str, Any]
    guess_number: int  # 0-based, 0 = first guess
    solved: bool
    failed: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "GameState":
        return GameState(
            playlist=d["playlist"],
            current_track=d["current_track"],
            guess_number=d["guess_number"],
            solved=d["solved"],
            failed=d["failed"],
        )


# ---------------------------------------------------------------------------
# Spotify helpers
# ---------------------------------------------------------------------------


def _spotify_token() -> str:
    """Fetch a client-credentials access token from Spotify."""
    if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
        raise ValueError(
            "SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET env vars must be set."
        )
    resp = requests.post(
        "https://accounts.spotify.com/api/token",
        data={"grant_type": "client_credentials"},
        auth=(SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET),
        timeout=10,
    )
    resp.raise_for_status()
    return str(resp.json()["access_token"])


def _extract_playlist_id(url: str) -> str:
    """Parse a Spotify playlist URL/URI and return the playlist ID."""
    uri_match = re.search(r"spotify:playlist:([A-Za-z0-9]+)", url)
    if uri_match:
        return uri_match.group(1)
    url_match = re.search(r"open\.spotify\.com/playlist/([A-Za-z0-9]+)", url)
    if url_match:
        return url_match.group(1)
    raise ValueError(f"Cannot parse playlist ID from: {url!r}")


def get_playlist_tracks(playlist_url: str) -> list[Track]:
    """Fetch all tracks from a public Spotify playlist."""
    playlist_id = _extract_playlist_id(playlist_url)
    token = _spotify_token()
    headers = {"Authorization": f"Bearer {token}"}

    tracks: list[Track] = []
    endpoint: str = (
        f"https://api.spotify.com/v1/playlists/{playlist_id}/tracks"
        f"?fields=next,items(track(id,name,artists(name)))&limit=100"
    )

    while endpoint:
        resp = requests.get(endpoint, headers=headers, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        for item in data.get("items", []):
            track_data = item.get("track")
            if not track_data or not track_data.get("id"):
                continue
            artist_names: list[str] = [
                a["name"] for a in track_data.get("artists", [])
            ]
            display = f"{', '.join(artist_names)} – {track_data['name']}"
            tracks.append(
                Track(
                    id=track_data["id"],
                    name=track_data["name"],
                    artists=artist_names,
                    display=display,
                )
            )
        endpoint = data.get("next") or ""

    if not tracks:
        raise ValueError("Playlist is empty or could not be read.")
    return tracks


# ---------------------------------------------------------------------------
# Audio helpers
# ---------------------------------------------------------------------------


def get_audio_clip(track: Track) -> Path:
    """
    Return path to a 16-second MP3 clip for the given track.
    Downloads via yt-dlp if not already cached.

    --no-check-certificate handles self-signed proxy/corporate TLS certs.
    Set YTDLP_BROWSER=firefox (or chrome/chromium) in .env to pass browser
    cookies through proxies that return 403 on YouTube searches.
    """
    cache_path = AUDIO_CACHE_DIR / f"{track.id}.mp3"
    if cache_path.exists():
        return cache_path

    # Search YouTube Music first (ytmsearch) — returns studio recordings, not
    # covers/ads/live versions. Fall back to regular YouTube if no result.
    artist_str = ', '.join(track.artists)
    search_query = f"{artist_str} {track.name}"
    tmp_template = str(AUDIO_CACHE_DIR / f"{track.id}_full.%(ext)s")

    # Format string: try bestaudio, fall back to any audio-only, then any
    # format that has audio — handles videos where only some clients work.
    fmt = "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best[acodec!=none]/best"

    cmd: list[str] = [
        "yt-dlp",
        # Search 5 candidates so yt-dlp can skip live/cover/long videos
        f"ytsearch5:{search_query}",
        "--format", fmt,
        "--extract-audio",
        "--audio-format", "mp3",
        "--audio-quality", "5",
        "--output", tmp_template,
        "--no-check-certificate",
        "--extractor-args", "youtube:player_client=web",
        "--js-runtimes", "deno:/usr/sbin/deno",
        # Skip anything over 12 min (mixes/albums) or a live stream
        "--match-filter", "duration < 720 & !is_live",
        # Stop after the first match that passes the filter
        "--max-downloads", "1",
        "--postprocessor-args",
        f"ffmpeg:-t {MAX_DURATION}",
    ]

    # Cookie file for proxies that block YouTube without auth.
    # Export once with:
    #   yt-dlp --cookies-from-browser firefox --cookies ~/yt-cookies.txt \
    #          --skip-download --no-check-certificate "https://www.youtube.com"
    # Then set YTDLP_COOKIES_FILE=/home/youruser/yt-cookies.txt in .env
    cookies_file = os.environ.get("YTDLP_COOKIES_FILE", "").strip()
    app.logger.warning(f"DEBUG cookies_file={repr(cookies_file)} exists={Path(cookies_file).exists() if cookies_file else False}")
    if cookies_file and Path(cookies_file).exists():
        cmd += ["--cookies", cookies_file]

    # Pass full environment so Deno can find its cache/home dirs
    env = os.environ.copy()
    env.setdefault("HOME", str(Path.home()))
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)
    # Exit code 101 = "--max-downloads reached" — not a real error
    if result.returncode != 0 and result.returncode != 101:
        combined = (result.stdout + result.stderr)[-600:]
        hint = ""
        if "deno" in combined.lower() or "js runtime" in combined.lower():
            hint = " (hint: install Deno — see install_deno.sh)"
        elif "403" in combined or "cookies" in combined.lower():
            hint = " (hint: set YTDLP_COOKIES_FILE in .env — see README)"
        elif "format is not available" in combined.lower():
            hint = " (hint: this video may be region-locked or unavailable)"
        raise RuntimeError(
            f"yt-dlp failed for '{track.display}':{hint}\n"
            f"stdout: {result.stdout[-300:]}\n"
            f"stderr: {result.stderr[-300:]}"
        )

    downloaded = AUDIO_CACHE_DIR / f"{track.id}_full.mp3"
    if not downloaded.exists():
        matches = list(AUDIO_CACHE_DIR.glob(f"{track.id}_full.*"))
        if not matches:
            raise RuntimeError("yt-dlp did not produce an output file.")
        downloaded = matches[0]

    downloaded.rename(cache_path)
    return cache_path


# ---------------------------------------------------------------------------
# Server-side store helpers
# Only the session_id (a short UUID) is stored in the cookie — tiny.
# ---------------------------------------------------------------------------


def _get_session_id() -> str:
    """Return the current session's ID, creating one if needed."""
    if "sid" not in session:
        session["sid"] = uuid.uuid4().hex
    return str(session["sid"])


def _load_game() -> GameState | None:
    sid = session.get("sid")
    if not sid:
        return None
    raw = GAME_STORE.get(sid)
    if raw is None:
        return None
    return GameState.from_dict(raw)


def _save_game(state: GameState) -> None:
    sid = _get_session_id()
    GAME_STORE[sid] = state.to_dict()


def _clear_game() -> None:
    sid = session.get("sid")
    if sid:
        GAME_STORE.pop(sid, None)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.route("/")
def index() -> str:
    # Kick back to /game if a round is currently in progress
    state = _load_game()
    if state is not None and not state.solved and not state.failed:
        return redirect(url_for("game"))  # type: ignore[return-value]
    return render_template("index.html")


@app.route("/api/set_playlist", methods=["POST"])
def set_playlist() -> tuple[Response, int]:
    """Load a Spotify playlist and store it server-side."""
    # Block if a round is in progress — player must finish or skip first
    current = _load_game()
    if current is not None and not current.solved and not current.failed:
        return jsonify({"error": "A round is already in progress. Finish it first!"}), 409
    body = request.get_json(silent=True) or {}
    url: str = str(body.get("url", "")).strip()
    if not url:
        return jsonify({"error": "No playlist URL provided."}), 400

    try:
        tracks = get_playlist_tracks(url)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else 0
        if status == 404:
            return jsonify({"error": "Playlist not found. Is it public?"}), 404
        return jsonify({"error": f"Spotify API error ({status})."}), 502
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"Unexpected error: {exc}"}), 500

    chosen = random.choice(tracks)
    state = GameState(
        playlist=[t.to_dict() for t in tracks],
        current_track=chosen.to_dict(),
        guess_number=0,
        solved=False,
        failed=False,
    )
    _save_game(state)
    return jsonify({"ok": True, "track_count": len(tracks)}), 200


@app.route("/game")
def game() -> str | Response:
    state = _load_game()
    if state is None:
        return redirect(url_for("index"))  # type: ignore[return-value]
    return render_template("game.html")


@app.route("/api/game_state")
def game_state() -> tuple[Response, int]:
    state = _load_game()
    if state is None:
        return jsonify({"error": "No active game."}), 404
    return jsonify(state.to_dict()), 200


@app.route("/api/audio")
def audio() -> Response:
    """Stream the 16-second clip for the current track."""
    state = _load_game()
    if state is None:
        return jsonify({"error": "No active game."}), 404  # type: ignore[return-value]

    track = Track(**{k: v for k, v in state.current_track.items()})
    try:
        clip_path = get_audio_clip(track)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 502  # type: ignore[return-value]

    return send_file(clip_path, mimetype="audio/mpeg")


@app.route("/api/search")
def search() -> tuple[Response, int]:
    """Return playlist tracks whose display name matches the query."""
    state = _load_game()
    if state is None:
        return jsonify({"error": "No active game."}), 404

    query = request.args.get("q", "").strip().lower()
    if not query:
        return jsonify([]), 200

    results = [t for t in state.playlist if query in t["display"].lower()]
    return jsonify(results[:20]), 200


@app.route("/api/guess", methods=["POST"])
def guess() -> tuple[Response, int]:
    """Submit a guess. Returns outcome and next allowed duration."""
    state = _load_game()
    if state is None:
        return jsonify({"error": "No active game."}), 404
    if state.solved or state.failed:
        return jsonify({"error": "Round already over."}), 400

    body = request.get_json(silent=True) or {}
    guessed_id: str = str(body.get("track_id", "")).strip()
    correct_id: str = state.current_track["id"]

    if guessed_id == correct_id:
        state.solved = True
        _save_game(state)
        return jsonify({
            "result": "correct",
            "correct_track": state.current_track,
            "guess_number": state.guess_number,
        }), 200

    # Wrong or skip — advance guess counter
    state.guess_number += 1
    if state.guess_number >= len(GUESS_INTERVALS):
        state.failed = True
        _save_game(state)
        return jsonify({
            "result": "failed",
            "correct_track": state.current_track,
        }), 200

    _save_game(state)
    return jsonify({
        "result": "wrong",
        "next_duration": GUESS_INTERVALS[state.guess_number],
        "guess_number": state.guess_number,
        "guesses_remaining": len(GUESS_INTERVALS) - state.guess_number,
    }), 200


@app.route("/api/next_round", methods=["POST"])
def next_round() -> tuple[Response, int]:
    """Pick a new random song from the same playlist."""
    state = _load_game()
    if state is None:
        return jsonify({"error": "No active game."}), 404

    state.current_track = random.choice(state.playlist)
    state.guess_number = 0
    state.solved = False
    state.failed = False
    _save_game(state)
    return jsonify({"ok": True}), 200


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5000)
