# Video DL

A little macOS app for downloading videos. Paste a link, pick a quality, and it saves to your Downloads folder. It's a native window on top of [yt-dlp](https://github.com/yt-dlp/yt-dlp), so it works with YouTube, Vimeo, X, TikTok, Reddit, Twitch and a ton of other sites.

## What it does

- paste, drop, or ⌘V a link anywhere in the window (it also offers whatever link you have copied)
- shows the thumbnail, title and length before you download
- quality picker with file sizes, defaults to the best one QuickTime can play
- video (mp4) or audio only (mp3)
- rename the file before it saves
- "Sign in with" uses your Safari, Firefox or Chromium login for videos that need an account
- the thumbnail fills in with color as it downloads

## Setup

Needs macOS, Python 3, yt-dlp and ffmpeg.

    brew install yt-dlp ffmpeg
    git clone https://github.com/sevpak/video-dl.git
    cd video-dl
    ./make_app.sh

That sets up a venv with pywebview and builds `/Applications/Video DL.app`. Run it again if you move the folder. You can also skip the app and run `.venv/bin/python app.py`.

## Tests

    python3 app.py test

## Note

Only download stuff you have the right to, and follow each site's terms.

## License

MIT
