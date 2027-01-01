// Finds the lyrics of a song among what engine/find_lyrics.py gets from lrclib.net.

// "Artist - Song (Official Video) [4K].mp3" -> "Artist Song"
function songTitle(file) {
  return file
    .replace(/\.[a-z0-9]{2,4}$/i, "")
    .replace(/\b[\w-]+\.(com|net|org|io|cc|app|to)\b/gi, " ") // the site it was downloaded from
    .replace(/[([{【](?=[^)\]}】]*\b(official|video|audio|lyrics?|visuali[sz]er|mv|m\/v|hd|hq|4k|remaster(ed)?|prod)\b)[^)\]}】]*[)\]}】]/gi, " ")
    .replace(/\b(official|music video|lyrics? video|visuali[sz]er|video|audio|lyrics?|mv|m\/v|hd|hq|4k)\b/gi, " ")
    .replace(/\b(ft|feat)\b\.?[^)\]-]*/gi, " ")
    .replace(/[_\-–—|()[\]{}【】‘’“”"]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

// Songs with their lyrics, each text once, those as long as the layer first.
function pickSongs(found, duration) {
  const seen = new Set();
  const far = (song) => (Math.abs(song.duration - duration) <= 3 ? 0 : 1);
  return found
    .filter(({ plainLyrics }) => {
      const text = (plainLyrics || "").toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
      return text && !seen.has(text) && seen.add(text);
    })
    .map(({ trackName, artistName, duration, plainLyrics, syncedLyrics }) => ({
      title: trackName, artist: artistName, duration, lyrics: plainLyrics.trim(), timed: syncedLyrics || "",
    }))
    .sort((a, b) => far(a) - far(b) || !a.timed - !b.timed)
    .slice(0, 6);
}

// Puts the "[01:23.45]" of timed lyrics before the same lines of a text, which may have been changed.
function addTimes(text, timed) {
  const same = (line) => line.toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
  const stamped = [...timed.matchAll(/^\s*(\[\d+:\d+(?:\.\d+)?\])(.*)$/gm)]
    .map(([, stamp, line]) => ({ stamp, line: same(line) }))
    .filter(({ line }) => line);
  const lines = text.split("\n");
  const wanted = lines.map(same);
  // The longest row of lines that both have in the same order, from the end to the start.
  const common = Array.from({ length: wanted.length + 1 }, () => new Array(stamped.length + 1).fill(0));
  for (let i = wanted.length - 1; i >= 0; i--) {
    for (let k = stamped.length - 1; k >= 0; k--) {
      common[i][k] = wanted[i] === stamped[k].line ? common[i + 1][k + 1] + 1 : Math.max(common[i + 1][k], common[i][k + 1]);
    }
  }
  for (let i = 0, k = 0; i < wanted.length && k < stamped.length; ) {
    if (wanted[i] === stamped[k].line) lines[i] = stamped[k++].stamp + lines[i++];
    else if (common[i + 1][k] >= common[i][k + 1]) i++;
    else k++;
  }
  return lines.join("\n");
}

// A title in two scripts, "YENA 최예나 캐치 캐치 Catch Catch", is often listed in one of them only.
// search: gives the songs for a text.
async function searchSongs(text, search) {
  const latin = text.replace(/[^\p{Script=Latin}\p{M}\p{N}\p{P}\s]+/gu, " ").replace(/\s+/g, " ").trim();
  const both = latin !== text && latin.length > 3 ? [latin, text] : [text];
  return (await Promise.all(both.map(search))).flat();
}

module.exports = { addTimes, songTitle, pickSongs, searchSongs };
