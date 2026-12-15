"""ARexx scripts that drive Directory Opus 5 through its own port, without the mouse."""

from __future__ import annotations

from .errors import AmigaError

ACTIONS = ("windows", "open", "read", "list", "select", "command", "close")

# Opus 5 answers "dopus version" with "5 82". Other programs use the same port
# name: Directory Opus 4 does, so the first port that says 5 is taken.
# Its answers go into upper-case variables only, and 'lister new' takes the path
# as it is while 'lister read' needs it in double quotes.
_HEAD = """/* Amigent: Directory Opus 5 */
options results
options failat 30
port = ''
do n = 1 to 9
  try = 'DOPUS.'n
  if show('P', try) then do
    address value try
    drop result
    'dopus version'
    if rc = 0 & symbol('RESULT') = 'VAR' then if word(result, 1) = '5' then do
      port = try
      leave
    end
  end
end
if port = '' then do
  say 'Directory Opus 5 is not running'
  exit 10
end
address value port
"""

_TAIL = """exit 0

gone:
say 'no Opus window' arg(1)'; action windows lists them'
exit 10

need: procedure
drop result
'lister query' arg(1) 'path'
if rc ~= 0 then call gone arg(1)
return

tell: procedure
h = arg(1)
path = ''; all = 0; sel = 0; busy = 0
drop result; 'lister query' h 'path'; if symbol('RESULT') = 'VAR' then path = result
drop result; 'lister query' h 'numentries'; if symbol('RESULT') = 'VAR' then all = result
drop result; 'lister query' h 'numselentries'; if symbol('RESULT') = 'VAR' then sel = result
drop result; 'lister query' h 'busy'; if symbol('RESULT') = 'VAR' then busy = result
role = ''
drop result; 'lister query source'
if symbol('RESULT') = 'VAR' then if pos(' 'h' ', ' 'result' ') > 0 then role = ' source'
drop result; 'lister query dest'
if symbol('RESULT') = 'VAR' then if pos(' 'h' ', ' 'result' ') > 0 then role = role' destination'
if busy = 1 then role = role' busy'
say h path '('all 'entries,' sel 'selected)'role
return
"""


def quote(text: str) -> str:
    """text as an ARexx string; one line only."""
    if any(ord(c) < 32 for c in text):
        raise AmigaError("one line, without control characters")
    return "'" + text.replace("'", "''") + "'"


def _handle(window: str, what: str = "window") -> str:
    window = str(window).strip()
    if not window.isdigit():
        raise AmigaError(f"{what} is a number from amiga_opus('windows')")
    return window


def _path(path: str) -> str:
    if ":" not in path or '"' in path:
        raise AmigaError("path is a full Amiga path such as 'Work:Games'")
    return quote(path)


def script(action: str, window: str = "", path: str = "", names: list[str] | None = None,
           on: bool = True, command: str = "", dest: str = "", limit: int = 500) -> str:
    """The complete ARexx script for one action."""
    if action == "windows":
        body = """drop result
'lister query all'
if rc ~= 0 | symbol('RESULT') ~= 'VAR' then say 'no Opus window is open'
else do
  all = result
  do i = 1 to words(all)
    call tell word(all, i)
  end
end
"""
    elif action == "open":
        body = f"""if ~exists({_path(path)}) then do
  say 'not there:' {_path(path)}
  exit 10
end
drop result
'lister new' {_path(path)}
if rc ~= 0 | symbol('RESULT') ~= 'VAR' then do
  say 'Opus did not open a window, rc' rc
  exit 10
end
h = word(result, 1)
'lister wait' h
call tell h
"""
    elif action == "read":
        h = _handle(window)
        body = f"""call need {h}
if ~exists({_path(path)}) then do
  say 'not there:' {_path(path)}
  exit 10
end
'lister read {h}' {quote(chr(34) + path + chr(34))}
'lister wait {h}'
call tell {h}
"""
    elif action == "list":
        h = _handle(window)
        body = f"""call need {h}
call tell {h}
'lister query {h} numentries'
n = result
do k = 0 to min(n, {max(1, int(limit))}) - 1
  drop i.
  'lister query {h} entry #'k 'stem I.'
  if rc ~= 0 then leave
  if i.type > 0 then kind = 'DIR '
  else kind = 'FILE'
  if i.selected = 1 then mark = '*'
  else mark = ' '
  say mark kind right(i.size, 10) i.protstring i.name
end
if k < n then say '... and' n - k 'more'
"""
    elif action == "select":
        h = _handle(window)
        names = [n for n in (names or []) if n]
        if not names:
            raise AmigaError("names is a list of entries, or ['*'] for all")
        state = "on" if on else "off"
        wanted = "".join(f"nm = upper({quote(n)}); want.nm = 1\n" for n in names if n != "*")
        every = 1 if "*" in names else 0
        left = "".join(f"nm = upper({quote(n)}); if want.nm = 1 then say 'not there:' {quote(n)}\n"
                       for n in names if n != "*")
        body = f"""call need {h}
want. = 0
{wanted}'lister query {h} numentries'
n = result
do k = 0 to n - 1
  drop i.
  'lister query {h} entry #'k 'stem I.'
  if rc ~= 0 then leave
  nm = upper(i.name)
  if {every} | want.nm > 0 then do
    'lister select {h} #'k '{state}'
    want.nm = 2
  end
end
'lister refresh {h}'
{left}call tell {h}
"""
    elif action == "command":
        h = _handle(window)
        if not command.strip():
            raise AmigaError("command is an Opus command such as 'Copy', 'MakeDir' or 'GetSizes'")
        to = f" dest {_handle(dest, 'dest')}" if str(dest).strip() else ""
        body = f"""call need {h}
{f"call need {_handle(dest, 'dest')}" if to else ""}
'command wait source {h}{to}' {quote(command.strip())}
if rc ~= 0 then say 'Opus answered rc' rc
'lister wait {h}'
call tell {h}
{f"call tell {_handle(dest, 'dest')}" if to else ""}
"""
    elif action == "close":
        h = _handle(window)
        body = f"call need {h}\n'lister close {h}'\nsay 'closed' {h}\n"
    else:
        raise AmigaError(f"action is one of {', '.join(ACTIONS)}")
    text = _HEAD + body + _TAIL
    try:
        text.encode("iso-8859-1")
    except UnicodeEncodeError as e:
        raise AmigaError(f"the Amiga has no character {e.object[e.start]!r}") from None
    return text
