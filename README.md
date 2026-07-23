# 🎵 Heardle – Your Personalised Music Guessing Game

A Songless-style game that works with **any public Spotify playlist**.
Paste a playlist link → hear a tiny clip → guess the song!

---

## Quick Start

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

You also need **ffmpeg** installed on your system (used by yt-dlp):

```bash
# macOS
brew install ffmpeg

# Ubuntu / Debian
sudo apt install ffmpeg

# Windows – download from https://ffmpeg.org/download.html
```

### 2. Get Spotify API credentials

1. Go to [developer.spotify.com/dashboard](https://developer.spotify.com/dashboard)
2. Create a new app (select "Web API")
3. Copy your **Client ID** and **Client Secret**

### 3. Set environment variables

```bash
cp .env.example .env
# Edit .env with your credentials
```

Or export directly:

```bash
export SPOTIFY_CLIENT_ID=your_id_here
export SPOTIFY_CLIENT_SECRET=your_secret_here
export FLASK_SECRET=any-random-string
```

### 4. Run

```bash
python app.py
```

Open [http://localhost:5000](http://localhost:5000) in your browser.

---

## Type checking

```bash
mypy app.py
```

---

## How it works

| Step | What happens |
|------|-------------|
| 1 | User pastes a public Spotify playlist URL |
| 2 | Backend fetches all tracks via Spotify Web API (Client Credentials – no login needed) |
| 3 | A random track is chosen and stored in the Flask session |
| 4 | `yt-dlp` searches YouTube for the song and downloads the first 16 seconds as MP3 |
| 5 | The clip is cached in `audio_cache/` so replays are instant |
| 6 | Frontend plays only the allowed snippet (0.1s → 0.5s → 2s → 4s → 8s → 16s) |
| 7 | The guess dropdown searches the playlist tracks client-side in real time |

---

## Guess intervals

| Guess | Duration |
|-------|---------|
| 1st   | 0.1 s  |
| 2nd   | 0.5 s  |
| 3rd   | 2.0 s  |
| 4th   | 4.0 s  |
| 5th   | 8.0 s  |
| 6th   | 16.0 s |

---

## Project structure

```
heardle/
├── app.py              # Flask backend (fully type-annotated)
├── requirements.txt
├── mypy.ini
├── .env.example
├── audio_cache/        # Downloaded MP3 clips (auto-created)
└── templates/
    ├── index.html      # Entry page (paste playlist link)
    └── game.html       # Guessing page
```

---

## Notes

- Audio clips are cached by Spotify track ID – they won't be re-downloaded on replay.
- The Spotify **Client Credentials** flow is used, so no user OAuth is required – any public playlist works.
- yt-dlp searches `ytsearch1:<artist> <track> official audio` to find the best match.
- Clear `audio_cache/` if you want to force fresh downloads.
