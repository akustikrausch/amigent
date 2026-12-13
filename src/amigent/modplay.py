"""A small, verified MOD playback workflow using HippoPlayer's ARexx port."""

from __future__ import annotations

import re

from .errors import AmigaError

_MARKER = "AMIGENT_MOD:"
_STATES = frozenset({"playing", "already_playing", "player_unavailable", "player_busy",
                     "not_verified", "stopped"})

# HippoPlayer's PLAY <path> clears its playlist. ADD, CHOOSE and bare PLAY
# preserve the existing entries. GET FNAM is the full path of the playing item,
# not the currently highlighted item. See HippoPlayer's puu016.s, ARexx support.
_SCRIPT = """/* Amigent: one MOD, no saved files or playlists */
options results
if ~show('P', 'HIPPOPLAYER') then do
  say 'AMIGENT_MOD:player_unavailable'
  exit 0
end
address 'HIPPOPLAYER'
wanted = {path}
'GET PLAY'
if rc ~= 0 | symbol('RESULT') ~= 'VAR' then signal uncertain
if result = '1' then do
  drop result
  'GET FNAM'
  if rc = 0 & symbol('RESULT') = 'VAR' then
    if translate(result) == translate(wanted) then do
      say 'AMIGENT_MOD:already_playing'
      exit 0
    end
  say 'AMIGENT_MOD:player_busy'
  exit 0
end
if result ~= '0' then signal uncertain
drop result
'GET NFIL'
if rc ~= 0 | symbol('RESULT') ~= 'VAR' then signal uncertain
if ~datatype(result, 'W') then signal uncertain
if result < 0 | result >= 16000 then signal uncertain
slot = result + 1
'ADD ' || wanted
if rc ~= 0 then signal uncertain
drop result
'GET NFIL'
if rc ~= 0 | symbol('RESULT') ~= 'VAR' then signal uncertain
if result ~= slot then signal uncertain
'CHOOSE ' || slot
if rc ~= 0 then signal uncertain
drop result
'GET CFIL'
if rc ~= 0 | symbol('RESULT') ~= 'VAR' then signal uncertain
if result ~= slot then signal uncertain
'PLAY'
if rc ~= 0 then signal uncertain
drop result
'GET PLAY'
if rc ~= 0 | symbol('RESULT') ~= 'VAR' then signal uncertain
if result ~= '1' then signal uncertain
drop result
'GET FNAM'
if rc ~= 0 | symbol('RESULT') ~= 'VAR' then signal uncertain
if translate(result) ~= translate(wanted) then signal uncertain
say 'AMIGENT_MOD:playing'
exit 0
uncertain:
say 'AMIGENT_MOD:not_verified'
exit 0
"""


def script(path: str) -> bytes:
    """Accept an exact absolute Amiga MOD path, not a command, URL or pattern."""
    if not re.fullmatch(r"[^:/]+:[^:]+", path) or path != path.strip():
        raise AmigaError("give an absolute Amiga file path, e.g. Work:Music/demo.mod")
    parts = path.split(":", 1)[1].split("/")
    if any(not p or p in {".", ".."} or p != p.strip() for p in parts):
        raise AmigaError("give a file path without empty or relative components")
    name = parts[-1].lower()
    if not (name.endswith(".mod") or name.startswith("mod.")) or len(name) <= 4:
        raise AmigaError("this tool accepts .mod or MOD. files only")
    if len(path) > 255 or any(ord(c) < 32 or 127 <= ord(c) < 160 or c in '#?*%[]|<>~;' for c in path):
        raise AmigaError("use a literal MOD path, without wildcards or control characters")
    try:
        # Amiga ARexx doubles the delimiter in a literal. The path never enters AmigaDOS.
        return _SCRIPT.format(path="'" + path.replace("'", "''") + "'").encode("iso-8859-1")
    except UnicodeEncodeError:
        raise AmigaError("the MOD path must use Amiga Latin-1 characters") from None


def result(rc: int, output: str) -> str:
    """Only trust a single recognized marker from a successful script run."""
    states = [line[len(_MARKER):] for line in output.splitlines() if line.startswith(_MARKER)]
    if rc == 0 and len(states) == 1 and states[0] in _STATES:
        return states[0]
    return "not_verified"
