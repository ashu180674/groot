#!/bin/bash
# Checks on real windows that a background task never changes the app or the desktop
# the user is in (Sources/BackgroundCheck.swift). Takes about half a minute, starts a
# browser that isn't running with an empty profile, and needs Accessibility for this
# terminal. Leave the keyboard alone meanwhile: switching apps yourself fails it.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
GROOT="${1:-$HERE/build/Groot.app/Contents/MacOS/Groot}"
PORT=18765
PAGES="$(mktemp -d)"
cat > "$PAGES/index.html" <<'PAGE'
<title>Anime</title><h1 id="who">Who is watching?</h1>
<button onclick="who.textContent='Watching as Ashutosh'">Ashutosh</button><button>Guest</button>
<label>Search <input oninput="found.textContent='Results for '+this.value"></label><p id="found"></p>
<p>Overlord</p><button onclick="more.textContent='Details of 1'">Details</button>
<p>Overlord II</p><button onclick="more.textContent='Details of 2'">Details</button><p id="more"></p>
<a href="watch.html">E1 The dawn</a><p>24 minutes</p><a href="watch.html">E1 The dawn</a>
<a href="http://localhost:18765/other.html" target="_blank">Fan site</a>
PAGE
echo '<title>E1</title><h1 id="state">Now playing</h1><button onclick="state.textContent='"'Paused'"'">Pause</button>' > "$PAGES/watch.html"
echo '<title>Another site</title><h1>Another site</h1>' > "$PAGES/other.html"
python3 -m http.server "$PORT" --bind 127.0.0.1 --directory "$PAGES" >/dev/null 2>&1 &
SERVER=$!
trap 'kill "$SERVER" 2>/dev/null; wait "$SERVER" 2>/dev/null || true; rm -rf "$PAGES"' EXIT
sleep 1
"$GROOT" --check-background "$PORT"
