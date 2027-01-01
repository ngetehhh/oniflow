"""Searches lrclib.net, a free collection of lyrics. Only the searched text is sent.

Usage: python find_lyrics.py TEXT
The answer goes to stdout as it comes: a JSON list. A problem goes to stderr in one line.
"""
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def search(text):
    url = "https://lrclib.net/api/search?q=" + urllib.parse.quote(text)
    request = urllib.request.Request(url, headers={"User-Agent": "lyrics-search/1.0"})
    with urllib.request.urlopen(request, timeout=12) as reply:
        return json.load(reply)


def main():
    for left in (1, 0):
        try:
            found = search(sys.argv[1])
            break
        except urllib.error.HTTPError as error:
            problem = f"The lyrics site has a problem right now (HTTP {error.code}). Try again later, or paste the lyrics."
        except (OSError, ValueError) as error:
            reason = getattr(error, "reason", None) or error
            problem = f"The lyrics site could not be reached ({reason}). Check your internet connection, or paste the lyrics."
        if not left:
            sys.exit(" ".join(problem.split()))
        time.sleep(1)
    print(json.dumps(found))


if __name__ == "__main__":
    main()
