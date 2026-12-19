"""Antigravity PreToolUse safety guard for Comic Workbench (Python 3.9+ stdlib, exit 0).

- Rule A: `force_ask` before `git push`.
- Rule B: `deny` (write/edit) / `force_ask` (run_command) on formal bundle or root symlink.
- Rule C: `deny` (write/edit) / `force_ask` (run_command) on real ComicWorkbench data dir.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

APP_NAME, DATA_DIR_NAME, PACKAGE_SCRIPT = "漫画工作台.app", "ComicWorkbench", "package_desktop.py"
WORKBENCH_MODULES = frozenset({"comic_workbench", "comic_workbench.cli"})
WORKBENCH_SCRIPTS = frozenset({"comic_studio.py", "start.sh", "launch.command"})
SHELL_BINS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
CONTROL_KEYWORDS = frozenset({"{", "}", "!", "if", "then", "else", "elif", "fi", "do", "done", "while", "until"})
PYTHON_BIN_RE = re.compile(r"^python(?:\d+(?:\.\d+)*)?$", re.IGNORECASE)
ENV_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
VAR_DEFAULT_RE = re.compile(r"\$\{(HOME|XDG_DATA_HOME)(?::-([^}]*))?\}")
VAR_SIMPLE_RE = re.compile(r"\$(HOME|XDG_DATA_HOME)(?![A-Za-z0-9_])")
QUOTED_STR_RE = re.compile(r"""('''|\"\"\"|'|\")(.*?)\1""", re.DOTALL)
GLOB_META_RE = re.compile(r"[*?[]")
NICE_NUM_RE = re.compile(r"^--?\d+$")
REDIR_RE = re.compile(r"&>>|&>|>>|>\||>&|<>|<<<|<<|<&|>|<")
SEP_RE = re.compile(r"&&|\|\||\|&|[;\n|&]")
ANSI_ESC_RE = re.compile(r"\\(?:([abefnrtvE\\'\"])|x([0-9a-fA-F]{1,2})|u([0-9a-fA-F]{1,4})|U([0-9a-fA-F]{1,8})|([0-7]{1,3}))")
_ANSI_MAP = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"'}
GIT_ARG_OPTS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env", "--attr-source"})
CODESIGN_ARG_OPTS = frozenset({"-s", "--sign", "-r", "--requirements", "-i", "--identifier", "--entitlements", "--keychain", "--prefix", "--options", "-o"})
READONLY_CMDS = frozenset({
    "ls", "stat", "readlink", "file", "cat", "head", "tail", "wc", "du", "df",
    "git", "rg", "grep", "egrep", "fgrep", "echo", "printf", "test", "[", "[[",
    "pwd", "which", "type", "basename", "dirname", "realpath", "tree", "diff",
    "cmp", "md5", "md5sum", "shasum", "sha256sum", "cksum", "strings",
    "hexdump", "od", "xxd", "less", "more", "ruff", "true", "false",
})
FIND_MUTATING = frozenset({"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fls", "-fprint", "-fprint0", "-fprintf"})
COPY_CMDS = frozenset({"cp", "ln", "rsync", "ditto", "install"})
DIST_DESTRUCTIVE = frozenset({"rm", "mv", "rmdir", "find"})
RULE_B_CMDS = COPY_CMDS | frozenset({
    "rm", "rmdir", "unlink", "mv", "chmod", "chown", "chflags", "touch", "mkdir",
    "tee", "truncate", "shred", "plutil", "sed", "xattr", "codesign", "tar", "unzip", "zip", "dd", "find",
})
_COPY_ARG_OPTS = {
    "cp": frozenset({"-t", "--target-directory", "-S", "--suffix"}),
    "ln": frozenset({"-t", "--target-directory", "-S", "--suffix"}),
    "install": frozenset({"-t", "--target-directory", "-m", "-o", "-g", "-S", "--suffix"}),
    "ditto": frozenset({"--arch", "--bom"}),
    "rsync": frozenset({"-e", "--rsh", "--exclude", "--include", "--filter", "--chmod", "--chown", "--suffix"}),
}
_WRAPPER_ARG_OPTS = {
    "exec": frozenset({"-a"}), "nohup": frozenset(), "builtin": frozenset(), "time": frozenset(),
    "sudo": frozenset({"-u", "-g", "-C", "-D", "-p", "-r", "-t", "-U", "-h"}),
    "timeout": frozenset({"-k", "--kill-after", "-s", "--signal"}),
}
_XARGS_ARG_OPTS = frozenset({"-I", "-J", "-L", "-l", "-n", "-P", "-s", "-E", "-e", "-d", "-a", "-R", "--replace", "--max-args", "--max-lines", "--max-procs", "--delimiter", "--arg-file"})


def _expand_env(raw: str, env: Mapping[str, str]) -> str:
    home, xdg = env.get("HOME") or os.path.expanduser("~"), env.get("XDG_DATA_HOME", "")

    def _sub(m: re.Match[str]) -> str:
        val = home if m.group(1) == "HOME" else xdg
        return val or (_expand_env(m.group(2), env) if m.group(2) is not None else "")

    text = VAR_SIMPLE_RE.sub(lambda m: home if m.group(1) == "HOME" else xdg, VAR_DEFAULT_RE.sub(_sub, raw))
    return home if text == "~" else (os.path.join(home, text[2:]) if text.startswith("~/") else text)


def _resolve_candidates(raw_path: str, base_dir: str, env: Mapping[str, str]) -> list[str]:
    exp = _expand_env(raw_path.strip(), env)
    if not exp:
        return []
    lex = os.path.normpath(exp if os.path.isabs(exp) else os.path.join(base_dir, exp))
    parent, leaf = os.path.dirname(lex), os.path.basename(lex)
    extra: list[str] = []
    if parent and leaf and not GLOB_META_RE.search(parent) and os.path.exists(parent):
        extra = [os.path.normpath(os.path.join(os.path.realpath(parent), leaf))]
    elif not GLOB_META_RE.search(lex) and os.path.exists(lex) and not os.path.islink(lex):
        extra = [os.path.normpath(os.path.realpath(lex))]
    return list(dict.fromkeys([lex, *extra]))


def _is_within(path: str, root: str) -> bool:
    np, nr = os.path.normpath(path), os.path.normpath(root)
    return np == nr or np.startswith(os.sep if nr == os.sep else nr + os.sep)


def _glob_matches(pattern: str, target: str, *, exact_depth: bool = False) -> bool:
    p_parts, t_parts = os.path.normpath(pattern).split(os.sep), os.path.normpath(target).split(os.sep)
    if "**" in p_parts:
        p_parts = p_parts[: p_parts.index("**")]
        return not exact_depth and len(t_parts) >= len(p_parts) and all(fnmatch.fnmatchcase(t, p) for p, t in zip(p_parts, t_parts))
    depth_ok = len(p_parts) == len(t_parts) if exact_depth else len(p_parts) >= len(t_parts)
    return depth_ok and all(fnmatch.fnmatchcase(t, p) for p, t in zip(p_parts, t_parts))


class GuardContext:
    def __init__(self, cwd: str, workspace_paths: Sequence[str], env: Mapping[str, str]) -> None:
        def _dedupe(paths: Sequence[str]) -> list[str]:
            return list(dict.fromkeys(
                c for p in paths
                for c in ([os.path.normpath(p)] + ([os.path.normpath(os.path.realpath(p))] if os.path.exists(p) else []))
            ))

        self.env = dict(env)
        default_root = os.path.normpath(str(Path(__file__).resolve().parent.parent.parent))
        self.cwd = os.path.normpath(_expand_env(cwd, self.env)) if cwd else default_root
        raw_ws = [_expand_env(p, self.env) for p in workspace_paths if isinstance(p, str) and p.strip()]
        self.workspace_roots = _dedupe(raw_ws or ([self.cwd] + ([default_root] if default_root != self.cwd else [])))
        self.formal_dist_dirs = _dedupe([os.path.join(w, "dist") for w in self.workspace_roots])
        self.formal_app_paths = list(dict.fromkeys(
            os.path.normpath(p) for w in self.workspace_roots for p in (os.path.join(w, "dist", APP_NAME), os.path.join(w, APP_NAME))
        ))
        home = self.env.get("HOME") or os.path.expanduser("~")
        raw_data = [os.path.join(home, sub, DATA_DIR_NAME) for sub in ("Library/Application Support", ".local/share")] if home else []
        xdg = _expand_env(self.env.get("XDG_DATA_HOME", "").strip(), self.env)
        if xdg:
            raw_data.append(os.path.join(xdg, DATA_DIR_NAME))
        self.user_data_dirs = _dedupe(raw_data)

    def matches(self, raw_path: str, base_dir: str, env: Mapping[str, str], roots: Sequence[str]) -> bool:
        for cand in _resolve_candidates(raw_path, base_dir, env):
            has_glob = bool(GLOB_META_RE.search(cand))
            if any(_is_within(cand, r) or (has_glob and _glob_matches(cand, r)) for r in roots):
                return True
        return False

    def matches_dist_destructive(
        self, raw_path: str, base_dir: str, env: Mapping[str, str], *, allow_ancestor: bool = False
    ) -> bool:
        for cand in _resolve_candidates(raw_path, base_dir, env):
            has_glob = bool(GLOB_META_RE.search(cand))
            if any(os.path.normpath(cand) == d or (has_glob and _glob_matches(cand, d, exact_depth=True)) for d in self.formal_dist_dirs):
                return True
            if allow_ancestor and any(_is_within(a, cand) for a in self.formal_app_paths):
                return True
        return False


def _parse_opts(
    args: Sequence[str], value_opts: Collection[str], *, stop_at_pos: bool = False
) -> tuple[list[tuple[str, str]], list[str]]:
    flags: list[tuple[str, str]] = []
    pos: list[str] = []
    idx, n = 0, len(args)
    while idx < n:
        tok = args[idx]
        if tok == "--":
            pos.extend(args[idx + 1 :])
            break
        if tok in value_opts and idx + 1 < n:
            flags.append((tok, args[idx + 1]))
            idx += 2
        elif tok.startswith("--") and "=" in tok:
            flags.append(tuple(tok.split("=", 1)))  # type: ignore[arg-type]
            idx += 1
        elif tok.startswith("-") and len(tok) > 1:
            flags.append((tok, ""))
            idx += 1
        elif stop_at_pos:
            pos.extend(args[idx:])
            break
        else:
            pos.append(tok)
            idx += 1
    return flags, pos


def _decode_ansi_c(text: str, start: int) -> tuple[str, int]:
    i, n = start, len(text)
    while i < n and text[i] != "'":
        i += 2 if text[i] == "\\" else 1

    def _rep(m: re.Match[str]) -> str:
        if m.group(1):
            return _ANSI_MAP[m.group(1)]
        code = int(m.group(5), 8) & 0xFF if m.group(5) else int(m.group(2) or m.group(3) or m.group(4), 16)
        return chr(code) if code <= 0x10FFFF else ""

    return ANSI_ESC_RE.sub(_rep, text[start:i]), (i + 1 if i < n else n)


def _scan_group(text: str, start: int, mode: str) -> tuple[str, list[str], int]:
    """Scan backtick (`bt`), balanced `(...)` (`paren`), or `$((...))` (`arith`)."""
    j, n, in_s, in_d, subs = start, len(text), False, False, []
    depth = 1 if mode == "paren" else 0
    while j < n:
        c = text[j]
        if mode == "bt":
            if c == "`":
                return text[start:j].strip(), subs, j + 1
            j += 2 if c == "\\" else 1
        elif in_s or c == "\\":
            in_s, j = (c != "'" if in_s else False), j + (1 if in_s else 2)
        elif not in_d and text[j : j + 2] == "$'":
            _, j = _decode_ansi_c(text, j + 2)
        elif not in_d and c == "'":
            in_s, j = True, j + 1
        elif c == '"':
            in_d, j = not in_d, j + 1
        elif mode == "arith" and ((text[j : j + 2] == "$(" and text[j : j + 3] != "$((") or c == "`"):
            inner, _, j = _scan_group(text, j + (1 if c == "`" else 2), "bt" if c == "`" else "paren")
            if inner:
                subs.append(inner)
        elif not in_d and c == "(":
            depth, j = depth + 1, j + 1
        elif not in_d and c == ")":
            if mode == "paren":
                depth -= 1
                if depth == 0:
                    return text[start:j].strip(), subs, j + 1
                j += 1
            elif depth > 0:
                depth, j = depth - 1, j + 1
            elif j + 1 < n and text[j + 1] == ")":
                return text[start - 3 : j + 2], subs, j + 2
            else:
                j += 1
        else:
            j += 1
    return (text[start - 3 : j] if mode == "arith" else text[start:j].strip()), subs, j


def _lex_shell(command: str) -> list[tuple[str, Any]]:
    """Single-pass POSIX-aware lexer emitting PUSH/POP scope events and segments."""
    events: list[tuple[str, Any]] = []
    raw_items: list[tuple[str, str]] = []
    embedded: list[str] = []
    word: list[str] = []
    has_word = quoted = in_s = in_d = False
    scope_depth = i = 0
    n = len(command)

    def _flush_word() -> None:
        nonlocal has_word, quoted
        if has_word:
            raw_items.append(("WORD", "".join(word)))
            word.clear()
            has_word = quoted = False

    def _flush_seg(op: str) -> None:
        _flush_word()
        argv, redirs, k = [], [], 0
        while k < len(raw_items):
            kind, val = raw_items[k]
            nxt = raw_items[k + 1][1] if k + 1 < len(raw_items) and raw_items[k + 1][0] == "WORD" else None
            if kind == "WORD":
                argv.append(val)
                k += 1
            else:
                if nxt is not None and (kind == "W" or (kind == "DUP" and nxt != "-" and not nxt.isdigit())):
                    redirs.append(nxt)
                k += 2 if nxt is not None else 1
        if argv or redirs or embedded:
            events.append(("SEG", (argv, redirs, list(embedded), op)))
        raw_items.clear()
        embedded.clear()

    while i < n:
        ch = command[i]
        if in_s:
            in_s = ch != "'"
            word.extend([ch] if in_s else [])
            i += 1
        elif in_d:
            if ch == "\\" and i + 1 < n and command[i + 1] in ('"', "\\", "$", "`", "\n"):
                word.extend([] if command[i + 1] == "\n" else [command[i + 1]])
                i += 2
            elif ch == '"':
                in_d, i = False, i + 1
            elif command[i : i + 3] == "$((":
                arith, subs, i = _scan_group(command, i + 3, "arith")
                word.append(arith)
                embedded.extend(subs)
            elif command[i : i + 2] == "$(" or ch == "`":
                inner, _, i = _scan_group(command, i + (1 if ch == "`" else 2), "bt" if ch == "`" else "paren")
                embedded.extend([inner] if inner else [])
            else:
                word.append(ch)
                i += 1
        elif ch.isspace() and ch != "\n":
            _flush_word()
            i += 1
        elif ch == "#" and not has_word:
            nl = command.find("\n", i)
            i = n if nl == -1 else nl
        elif command[i : i + 2] == "$'":
            decoded, i = _decode_ansi_c(command, i + 2)
            word.append(decoded)
            has_word = quoted = True
        elif ch in ("'", '"'):
            in_s, in_d, has_word, quoted, i = ch == "'", ch == '"', True, True, i + 1
        elif ch == "\\":
            has_word = quoted = True
            word.extend([command[i + 1]] if i + 1 < n and command[i + 1] != "\n" else [])
            i += 2
        elif command[i : i + 2] in ("$(", "<(", ">(") or ch == "`":
            if command[i : i + 3] == "$((":
                arith, subs, i = _scan_group(command, i + 3, "arith")
                word.append(arith)
                embedded.extend(subs)
            else:
                inner, _, i = _scan_group(command, i + (1 if ch == "`" else 2), "bt" if ch == "`" else "paren")
                embedded.extend([inner] if inner else [])
            has_word = True
        elif ch == "(" and not has_word and not embedded and all(k == "WORD" and v in CONTROL_KEYWORDS for k, v in raw_items):
            raw_items.clear()
            scope_depth += 1
            events.append(("PUSH", None))
            i += 1
        elif ch == ")" and scope_depth > 0:
            _flush_seg("")
            scope_depth -= 1
            events.append(("POP", None))
            i += 1
        elif ch in (">", "<") or command[i : i + 2] == "&>":
            m = REDIR_RE.match(command, i)
            assert m is not None
            op = m.group(0)
            if ch in (">", "<") and has_word and not quoted and "".join(word).isdigit():
                word.clear()
                has_word = False
            else:
                _flush_word()
            raw_items.append(("DUP" if op == ">&" else ("W" if op in ("&>>", "&>", ">>", ">|", ">", "<>") else "R"), op))
            i = m.end()
        elif ch in ";|&\n":
            m = SEP_RE.match(command, i)
            assert m is not None
            _flush_seg(m.group(0))
            i = m.end()
        else:
            word.append(ch)
            has_word, i = True, i + 1
    _flush_seg("")
    return events


def _unwrap_command(
    tokens: Sequence[str], base_dir: str, env: Mapping[str, str]
) -> tuple[list[str], dict[str, str], str, bool]:
    cur, seg_env, seg_cwd = list(tokens), dict(env), base_dir
    for _ in range(16):
        while cur and cur[0] in CONTROL_KEYWORDS:
            cur.pop(0)
        while cur and ENV_ASSIGN_RE.match(cur[0]):
            m = ENV_ASSIGN_RE.match(cur.pop(0))
            assert m is not None
            seg_env[m.group(1)] = _expand_env(m.group(2), seg_env)
        if not cur:
            return [], seg_env, seg_cwd, False

        base = os.path.basename(cur[0])
        if base == "env":
            idx, n, split_str = 1, len(cur), None
            while idx < n and cur[idx] != "--":
                tok = cur[idx]
                if tok.startswith("--"):
                    k, has_eq, v = tok.partition("=")
                    val = v if has_eq else (cur[idx + 1] if idx + 1 < n else "")
                    step = 1 if has_eq or k not in ("--unset", "--chdir", "--split-string") else 2
                    if k == "--unset":
                        seg_env.pop(val, None)
                    elif k == "--chdir" and val:
                        cands = _resolve_candidates(val, seg_cwd, seg_env)
                        seg_cwd = cands[0] if cands else seg_cwd
                    elif k == "--split-string":
                        split_str, idx = val, idx + step
                        break
                    idx += step
                elif tok.startswith("-") and len(tok) > 1:
                    for pos, ch in enumerate(tok[1:]):
                        rest_f = tok[pos + 2 :]
                        if ch in ("S", "u", "C"):
                            val = rest_f or (cur[idx + 1] if idx + 1 < n else "")
                            idx += 1 if rest_f else 2
                            if ch == "S":
                                split_str = val
                            elif ch == "u":
                                seg_env.pop(val, None)
                            elif val:
                                cands = _resolve_candidates(val, seg_cwd, seg_env)
                                seg_cwd = cands[0] if cands else seg_cwd
                            break
                    else:
                        idx += 1
                    if split_str is not None:
                        break
                else:
                    break
            idx += 1 if split_str is None and idx < n and cur[idx] == "--" else 0
            if split_str is not None:
                ev = _lex_shell(split_str)
                split_argv = ev[0][1][0] if ev and ev[0][0] == "SEG" else []
                cur = (["env"] if split_argv and split_argv[0].startswith("-") else []) + split_argv + cur[idx:]
            else:
                cur = cur[idx:]
        elif base == "command":
            flags, cur = _parse_opts(cur[1:], (), stop_at_pos=True)
            if any(k in ("-v", "-V") or (not k.startswith("--") and any(c in k[1:] for c in "vV")) for k, _ in flags):
                return [], seg_env, seg_cwd, True
        elif base == "nice":
            idx = 1
            while idx < len(cur) and cur[idx] != "--" and (cur[idx] == "-n" or cur[idx].startswith("-n") or NICE_NUM_RE.match(cur[idx])):
                idx += 2 if cur[idx] == "-n" else 1
            cur = cur[idx + (1 if idx < len(cur) and cur[idx] == "--" else 0) :]
        elif base in _WRAPPER_ARG_OPTS:
            _, rest = _parse_opts(cur[1:], _WRAPPER_ARG_OPTS[base], stop_at_pos=True)
            cur = rest[1:] if base == "timeout" and rest else rest
        else:
            break
    return cur, seg_env, seg_cwd, False


def _has_short_flag(args: Sequence[str], chars: str) -> bool:
    return any(k.startswith("-") and not k.startswith("--") and any(c in k[1:] for c in chars) for k, _ in _parse_opts(args, ())[0])


def _parse_python(cmd: str, args: Sequence[str]) -> tuple[str, str, list[str]] | None:
    if not PYTHON_BIN_RE.match(os.path.basename(cmd)):
        return None
    idx, n = 0, len(args)
    while idx < n and args[idx] != "--":
        tok = args[idx]
        if tok in ("-W", "-X", "--check-hash-based-pycs"):
            idx += 2
        elif tok.startswith("--"):
            idx += 1
        elif tok.startswith("-") and len(tok) > 1:
            for pos, ch in enumerate(tok[1:]):
                rest = tok[pos + 2 :]
                if ch in ("c", "m"):
                    return ("code" if ch == "c" else "module"), (rest or (args[idx + 1] if idx + 1 < n else "")), list(args[idx + (1 if rest else 2) :])
                if ch in ("W", "X"):
                    idx += 0 if rest else 1
                    break
            idx += 1
        else:
            return "script", tok, list(args[idx + 1 :])
    return None


def _tar_targets(args: Sequence[str], base_dir: str) -> tuple[bool, list[str]]:
    mode, archive, tdir, idx, n = "", None, None, 0, len(args)
    if args and args[0] and not args[0].startswith("-"):
        mode, idx = args[0], 1
        if "f" in args[0] and idx < n:
            archive, idx = args[idx], idx + 1
    creating = extracting = listing = False
    while idx < n and args[idx] != "--":
        tok = args[idx]
        if tok.startswith("--"):
            k, has_eq, v = tok.partition("=")
            val = v if has_eq else (args[idx + 1] if idx + 1 < n else None)
            if k == "--file":
                archive = val if val is not None else archive
            elif k == "--directory":
                tdir = val if val is not None else tdir
            elif k in ("--create", "--append", "--update", "--delete"):
                creating = True
            elif k in ("--extract", "--get"):
                extracting = True
            elif k == "--list":
                listing = True
            idx += 1 if has_eq or k not in ("--file", "--directory") else 2
        elif tok.startswith("-") and len(tok) > 1:
            for pos, ch in enumerate(tok[1:]):
                rest_f = tok[pos + 2 :]
                if ch in ("f", "C"):
                    val = rest_f or (args[idx + 1] if idx + 1 < n else None)
                    if ch == "f":
                        archive = val if val is not None else archive
                    else:
                        tdir = val if val is not None else tdir
                    idx += 0 if rest_f or idx + 1 >= n else 1
                    break
                mode += ch
            idx += 1
        else:
            idx += 1
    creating, extracting, listing = creating or any(c in mode for c in "cru"), extracting or ("x" in mode), listing or ("t" in mode)
    if listing and not creating and not extracting:
        return False, []
    return (creating or extracting), ([archive] if creating and archive and archive != "-" else []) + ([tdir or base_dir] if extracting else [])


def _is_readonly(cmd_base: str, args: Sequence[str]) -> bool:
    if cmd_base in READONLY_CMDS or cmd_base in ("cd", "pushd", "popd", "export", "unset"):
        return True
    if cmd_base in SHELL_BINS:
        return _parse_shell_args(args)[2]
    if cmd_base == "sed":
        for k, _ in _parse_opts(args, ("-e", "-f"))[0]:
            if k == "--in-place" or k.startswith("-i") or (not k.startswith("--") and "i" in k[1:].split("e")[0].split("f")[0]):
                return False
        return True
    if cmd_base == "codesign":
        flags = _parse_opts(args, CODESIGN_ARG_OPTS)[0]
        has_w = any(k in ("-s", "--sign", "--remove-signature") or (not k.startswith("--") and "s" in k[1:]) for k, _ in flags)
        has_r = any(k in ("--verify", "--display") or (not k.startswith("--") and ("v" in k[1:] or "d" in k[1:])) for k, _ in flags)
        return has_r and not has_w
    checks = {
        "find": lambda: not any(t in FIND_MUTATING for t in args),
        "xattr": lambda: not _has_short_flag(args, "dwc"),
        "plutil": lambda: ("-lint" in args or "-p" in args) and "-o" not in args,
        "tar": lambda: not _tar_targets(args, ".")[0],
        "unzip": lambda: _has_short_flag(args, "ltvZ"),
        "zip": lambda: any(t in ("-T", "-sf", "-h", "--help", "-v") for t in args),
    }
    return checks[cmd_base]() if cmd_base in checks else False


def _inspect_package_desktop(
    cmd: str, args: Sequence[str], py_info: tuple[str, str, list[str]] | None,
    ctx: GuardContext, base_dir: str, env: Mapping[str, str],
) -> dict[str, str] | None:
    script_path, s_args = (cmd, list(args)) if os.path.basename(cmd) == PACKAGE_SCRIPT else (None, [])
    if script_path is None and py_info is not None:
        kind, target, rest = py_info
        if kind == "script" and os.path.basename(target) == PACKAGE_SCRIPT:
            script_path, s_args = target, rest
        elif kind == "module" and (target == "scripts.package_desktop" or target.endswith(".package_desktop")):
            script_path, s_args = os.path.join(base_dir, "scripts", PACKAGE_SCRIPT), rest
    if script_path is None:
        return None
    flags, pos = _parse_opts(s_args, ())
    if any(k in ("-h", "--help") for k, _ in flags):
        return {"decision": "allow"}
    if any(k.startswith("--") and len(k) >= 3 and "--install-root-link".startswith(k) for k, _ in flags):
        return {"decision": "force_ask", "reason": f"检测到打包命令包含 --install-root-link，将改写根目录 {APP_NAME} 软链接，请确认。"}
    if pos:
        tdir = pos[0]
        if ctx.matches(tdir, base_dir, env, ctx.formal_dist_dirs) or ctx.matches(tdir, base_dir, env, ctx.formal_app_paths) or ctx.matches(os.path.join(tdir, APP_NAME), base_dir, env, ctx.formal_app_paths):
            return {"decision": "force_ask", "reason": f"检测到打包输出目录将写入正式入口（dist/{APP_NAME} 或根目录 {APP_NAME}），请确认。"}
        return {"decision": "allow"}
    for cand in _resolve_candidates(script_path, base_dir, env):
        if ctx.matches(os.path.join(os.path.dirname(os.path.dirname(cand)), "dist"), base_dir, env, ctx.formal_dist_dirs):
            return {"decision": "force_ask", "reason": f"检测到未指定目录的打包调用，默认会替换仓库 dist/{APP_NAME}，请确认。"}
    return {"decision": "allow"}


def _parse_shell_args(args: Sequence[str]) -> tuple[str | None, list[str], bool]:
    """Return `(c_script, positional_script_and_args, has_noexec)` for `sh/bash/zsh`."""
    idx, noexec = 0, False
    while idx < len(args) and args[idx] != "--":
        tok = args[idx]
        if tok == "--noexec":
            noexec, idx = True, idx + 1
        elif tok in ("-o", "+o"):
            noexec = noexec or (idx + 1 < len(args) and args[idx + 1] == "noexec")
            idx += 2
        elif tok.startswith("-") and not tok.startswith("--") and len(tok) > 1:
            fl = tok[1:]
            noexec = noexec or ("n" in fl)
            if "c" in fl:
                return (args[idx + 1] if idx + 1 < len(args) else ""), [], noexec
            idx += 2 if fl.endswith("o") else 1
        elif tok.startswith("--"):
            idx += 1
        else:
            break
    idx += 1 if idx < len(args) and args[idx] == "--" else 0
    return None, list(args[idx:]), noexec


def _inspect_workbench_launch(
    cmd: str, args: Sequence[str], py_info: tuple[str, str, list[str]] | None,
    ctx: GuardContext, base_dir: str, env: Mapping[str, str],
) -> dict[str, str] | None:
    cmd_base, launch_args = os.path.basename(cmd), None
    if cmd_base == "comic-workbench" or cmd_base in WORKBENCH_SCRIPTS:
        launch_args = list(args)
    elif py_info is not None and ((py_info[0] == "module" and py_info[1] in WORKBENCH_MODULES) or (py_info[0] == "script" and os.path.basename(py_info[1]) == "comic_studio.py")):
        launch_args = py_info[2]
    elif cmd_base in SHELL_BINS:
        _, pos, noexec = _parse_shell_args(args)
        if not noexec and pos and os.path.basename(pos[0]) in WORKBENCH_SCRIPTS:
            launch_args = pos[1:]
    if launch_args is None:
        return None
    flags, pos = _parse_opts(launch_args, ())
    if any(k in ("-h", "--help", "--version", "--diagnose") for k, _ in flags):
        return {"decision": "allow"}
    if pos:
        return {"decision": "force_ask", "reason": "检测到启动漫画工作台指向用户真实作品目录（ComicWorkbench），请确认。"} if ctx.matches(pos[0], base_dir, env, ctx.user_data_dirs) else {"decision": "allow"}
    comic_root = env.get("COMIC_DATA_ROOT", "").strip()
    return {"decision": "allow"} if (comic_root and not ctx.matches(comic_root, base_dir, env, ctx.user_data_dirs)) else {
        "decision": "force_ask", "reason": "检测到无目录参数启动漫画工作台，将默认读写用户真实作品目录（ComicWorkbench），请确认。",
    }


def _check_inline_python(code: str, ctx: GuardContext, base_dir: str, env: Mapping[str, str]) -> dict[str, str] | None:
    for m in QUOTED_STR_RE.finditer(code):
        lit = m.group(2)
        if lit and ctx.matches(lit, base_dir, env, ctx.formal_app_paths):
            return {"decision": "force_ask", "reason": f"检测到 python -c 内联脚本涉及正式打包入口（{APP_NAME}），请确认。"}
        if lit and ctx.matches(lit, base_dir, env, ctx.user_data_dirs):
            return {"decision": "force_ask", "reason": "检测到 python -c 内联脚本涉及用户真实作品目录（ComicWorkbench），请确认。"}
    expanded = _expand_env(code, env)
    if any(d in expanded for d in ctx.user_data_dirs) or f"Library/Application Support/{DATA_DIR_NAME}" in code or f".local/share/{DATA_DIR_NAME}" in code:
        return {"decision": "force_ask", "reason": "检测到 python -c 内联脚本涉及用户真实作品目录（ComicWorkbench），请确认。"}
    return None


def _check_rule_b(
    cmd_base: str, args: Sequence[str], ctx: GuardContext, base_dir: str, env: Mapping[str, str]
) -> dict[str, str] | None:
    if cmd_base not in RULE_B_CMDS or _is_readonly(cmd_base, args):
        return None
    dist_targets: list[str] | None = None
    if cmd_base == "dd":
        targets = [t[3:] for t in args if t.startswith("of=")]
    elif cmd_base in COPY_CMDS:
        flags, pos = _parse_opts(args, _COPY_ARG_OPTS.get(cmd_base, ()))
        tdir = next((v for k, v in flags if k in ("-t", "--target-directory") and v), None)
        if tdir is not None:
            targets = [tdir] + [os.path.join(tdir, os.path.basename(s.rstrip("/"))) for s in pos if s.rstrip("/")]
        elif cmd_base == "install" and any(k in ("-d", "--directory") for k, _ in flags):
            targets = pos
        elif len(pos) >= 2:
            targets = [pos[-1]] + [os.path.join(pos[-1], os.path.basename(s.rstrip("/"))) for s in pos[:-1] if s.rstrip("/")]
        else:
            targets = [os.path.join(base_dir, os.path.basename(pos[0].rstrip("/")))] if len(pos) == 1 and cmd_base == "ln" and pos[0].rstrip("/") else pos
    elif cmd_base == "plutil":
        flags, pos = _parse_opts(args, ("-o",))
        targets = [v for k, v in flags if k == "-o" and v] or pos
    elif cmd_base == "tar":
        targets = _tar_targets(args, base_dir)[1]
    elif cmd_base == "unzip":
        targets = [next((v if k == "-d" else k[2:] for k, v in _parse_opts(args, ("-d",))[0] if (k == "-d" and v) or (k.startswith("-d") and len(k) > 2)), base_dir)]
    elif cmd_base == "zip":
        targets = _parse_opts(args, ())[1][:1]
    elif cmd_base == "find":
        roots, idx, after_dd = [], 0, False
        while idx < len(args):
            tok = args[idx]
            if not after_dd and tok == "--":
                after_dd, idx = True, idx + 1
            elif not after_dd and tok == "-f" and idx + 1 < len(args):
                roots.append(args[idx + 1])
                idx += 2
            elif not after_dd and tok.startswith("-") and len(tok) > 1 and all(c in "HLPEXdsx" for c in tok[1:]):
                idx += 1
            elif tok.startswith("-") or tok in ("(", ")", "!"):
                break
            else:
                roots.append(tok)
                idx += 1
        targets = roots or [base_dir]
    else:
        flags, pos = _parse_opts(args, ("-t", "--target-directory") if cmd_base == "mv" else ())
        targets = [v for _, v in flags if v] + pos
        if cmd_base == "mv" and len(pos) >= 2:
            targets.extend(os.path.join(pos[-1], os.path.basename(s.rstrip("/"))) for s in pos[:-1] if s.rstrip("/"))
            dist_targets = pos[:-1]

    if any(ctx.matches(t, base_dir, env, ctx.formal_app_paths) for t in targets):
        return {"decision": "force_ask", "reason": f"检测到命令 {cmd_base} 将改动正式打包入口（dist/{APP_NAME} 或根目录 {APP_NAME}），请确认。"}
    if cmd_base in DIST_DESTRUCTIVE and any(
        ctx.matches_dist_destructive(t, base_dir, env, allow_ancestor=(cmd_base == "find"))
        for t in (targets if dist_targets is None else dist_targets)
    ):
        return {"decision": "force_ask", "reason": f"检测到命令 {cmd_base} 可能删除或改动仓库 dist 目录及正式版 dist/{APP_NAME}，请确认。"}
    return None


def _evaluate_tokens(
    tokens: Sequence[str], ctx: GuardContext, seg_cwd: str, seg_env: Mapping[str, str],
    raw_pipe: Sequence[str], split_pipe: Sequence[str], depth: int, *, unwrap: bool = False,
) -> dict[str, str]:
    if unwrap:
        tokens, seg_env, seg_cwd, ro_wrap = _unwrap_command(tokens, seg_cwd, seg_env)
        if ro_wrap or not tokens:
            return {"decision": "allow"}
    cmd, args = tokens[0], list(tokens[1:])
    cmd_base = os.path.basename(cmd)

    if cmd_base == "eval":
        return _evaluate_command_text(" ".join(args[1:] if args and args[0] == "--" else args), ctx, seg_cwd, seg_env, depth + 1)
    if cmd_base == "xargs":
        flags, sub = _parse_opts(args, _XARGS_ARG_OPTS, stop_at_pos=True)
        nul = any(k in ("-0", "--null") for k, _ in flags)
        repl = next((v if k in ("-I", "--replace") else k[2:] for k, v in flags if k in ("-I", "--replace") or (k.startswith("-I") and len(k) > 2)), None)
        batches = ([[t.replace(repl, item) for t in sub] for item in raw_pipe] if repl and raw_pipe else [sub + list(raw_pipe if nul else split_pipe)]) if sub else []
        for expanded in batches:
            res = _evaluate_tokens(expanded, ctx, seg_cwd, seg_env, [], [], depth + 1, unwrap=True)
            if res["decision"] != "allow":
                return res
        return {"decision": "allow"}
    if cmd_base in SHELL_BINS:
        c_script, _, noexec = _parse_shell_args(args)
        if noexec:
            return {"decision": "allow"}
        if c_script is not None:
            return _evaluate_command_text(c_script, ctx, seg_cwd, seg_env, depth + 1)
    if cmd_base == "git":
        _, git_pos = _parse_opts(args, GIT_ARG_OPTS, stop_at_pos=True)
        return {"decision": "force_ask", "reason": "检测到 git push 操作。按仓库规范，未经用户明确要求不推送远程仓库，请确认是否继续。"} if git_pos and git_pos[0] == "push" else {"decision": "allow"}

    py_info = _parse_python(cmd, args)
    for res in (
        _inspect_package_desktop(cmd, args, py_info, ctx, seg_cwd, seg_env),
        _inspect_workbench_launch(cmd, args, py_info, ctx, seg_cwd, seg_env),
        _check_inline_python(py_info[1], ctx, seg_cwd, seg_env) if py_info and py_info[0] == "code" else None,
        _check_rule_b(cmd_base, args, ctx, seg_cwd, seg_env),
    ):
        if res is not None and res["decision"] != "allow":
            return res

    if not _is_readonly(cmd_base, args):
        comic_root = seg_env.get("COMIC_DATA_ROOT", "").strip()
        if comic_root and ctx.matches(comic_root, seg_cwd, seg_env, ctx.user_data_dirs):
            return {"decision": "force_ask", "reason": f"检测到命令 {cmd_base} 将 COMIC_DATA_ROOT 指向用户真实作品目录（ComicWorkbench），请确认。"}
        for tok in args:
            val = tok.split("=", 1)[1] if ((tok.startswith("--") and "=" in tok) or tok.startswith(("of=", "if="))) else ("" if not tok or tok == "-" or tok.startswith("-") else tok)
            cands = ([val, val[5:].split("?", 1)[0]] if val.startswith("file:") else [val]) if val else []
            if any(ctx.matches(c, seg_cwd, seg_env, ctx.user_data_dirs) for c in cands):
                return {"decision": "force_ask", "reason": f"检测到非只读命令 {cmd_base} 的参数指向用户真实作品目录（ComicWorkbench），请确认。"}
    return {"decision": "allow"}


def _evaluate_command_text(
    command: str, ctx: GuardContext, base_dir: str, env: Mapping[str, str], depth: int = 0
) -> dict[str, str]:
    if not command or not command.strip() or depth > 6:
        return {"decision": "allow"}
    current_cwd, current_env = base_dir, dict(env)
    scope_stack: list[tuple[str, dict[str, str]]] = []
    raw_pipe: list[str] = []
    split_pipe: list[str] = []

    for kind, data in _lex_shell(command):
        if kind in ("PUSH", "POP"):
            if kind == "PUSH":
                scope_stack.append((current_cwd, dict(current_env)))
            elif scope_stack:
                current_cwd, current_env = scope_stack.pop()
            raw_pipe = split_pipe = []
            continue

        argv, write_redirs, embedded, op = data
        tokens, seg_env, seg_cwd, ro_wrap = _unwrap_command(argv, current_cwd, current_env)
        for sub_cmd in embedded:
            sub_res = _evaluate_command_text(sub_cmd, ctx, seg_cwd, seg_env, depth + 1)
            if sub_res["decision"] != "allow":
                return sub_res
        for target in write_redirs:
            if ctx.matches(target, seg_cwd, seg_env, ctx.formal_app_paths):
                return {"decision": "force_ask", "reason": f"检测到 shell 重定向目标指向正式打包入口（dist/{APP_NAME} 或根目录 {APP_NAME}），请确认。"}
            if ctx.matches(target, seg_cwd, seg_env, ctx.user_data_dirs):
                return {"decision": "force_ask", "reason": "检测到 shell 重定向目标指向用户真实作品目录（ComicWorkbench），请确认。"}
        if ro_wrap or not tokens:
            raw_pipe = split_pipe = []
            continue

        cmd_base, args = os.path.basename(tokens[0]), tokens[1:]
        if cmd_base in ("cd", "pushd", "export", "unset"):
            if op in (";", "&&", "\n", ""):
                if cmd_base in ("cd", "pushd"):
                    pos = _parse_opts(args, ())[1]
                    dest = pos[0] if pos else (seg_env.get("HOME") or os.path.expanduser("~"))
                    cands = [] if dest == "-" else _resolve_candidates(dest, seg_cwd, seg_env)
                    current_cwd = cands[0] if cands else current_cwd
                elif cmd_base == "export":
                    for m in (ENV_ASSIGN_RE.match(t) for t in args):
                        if m:
                            current_env[m.group(1)] = _expand_env(m.group(2), seg_env)
                else:
                    for tok in (t for t in args if not t.startswith("-")):
                        current_env.pop(tok, None)
            raw_pipe = split_pipe = []
            continue

        res = _evaluate_tokens(tokens, ctx, seg_cwd, seg_env, raw_pipe, split_pipe, depth)
        if res["decision"] != "allow":
            return res
        if op in ("|", "|&") and cmd_base in ("echo", "printf"):
            vals = [t for t in args if t not in ("-n", "-e", "-E")] if cmd_base == "echo" else list(args[1:] if len(args) >= 2 else args)
            raw_pipe = [ln for item in vals for ln in (item.splitlines() or [item])]
            split_pipe = [tok for ln in raw_pipe for tok in ln.split()]
        else:
            raw_pipe = split_pipe = []
    return {"decision": "allow"}


def evaluate_hook_payload(payload: Mapping[str, Any], env: Mapping[str, str] | None = None) -> dict[str, str]:
    if not isinstance(payload, Mapping) or not isinstance(payload.get("toolCall"), Mapping):
        return {"decision": "allow"}
    tc = payload["toolCall"]
    name, args = str(tc.get("name") or "").strip(), tc.get("args") if isinstance(tc.get("args"), Mapping) else {}
    ctx = GuardContext(
        cwd=payload.get("cwd") if isinstance(payload.get("cwd"), str) else "",
        workspace_paths=payload.get("workspacePaths") if isinstance(payload.get("workspacePaths"), list) else [],
        env=os.environ if env is None else env,
    )
    if name in ("write_file", "edit_file"):
        p = args.get("Path") or args.get("TargetFile") or args.get("path")
        if isinstance(p, str) and p.strip():
            if ctx.matches(p, ctx.cwd, ctx.env, ctx.formal_app_paths):
                return {"decision": "deny", "reason": f"禁止直接写入或编辑正式打包入口（dist/{APP_NAME} 或根目录 {APP_NAME} 软链接）。请改源码或先取得用户同意。"}
            if ctx.matches(p, ctx.cwd, ctx.env, ctx.user_data_dirs):
                return {"decision": "deny", "reason": "禁止直接写入或编辑用户的真实作品数据目录（ComicWorkbench）。自动化测试与调试请改用临时目录。"}
    elif name == "run_command":
        cmd = args.get("CommandLine") or args.get("commandLine")
        if isinstance(cmd, str) and cmd.strip():
            return _evaluate_command_text(cmd, ctx, ctx.cwd, ctx.env)
    return {"decision": "allow"}


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw and raw.strip() else None
        res = evaluate_hook_payload(payload) if isinstance(payload, dict) else {"decision": "allow"}
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        res = {"decision": "allow"}
    d = res.get("decision", "allow")
    out: dict[str, str] = {"decision": d if d in ("allow", "deny", "ask", "force_ask") else "allow"}
    if res.get("reason"):
        out["reason"] = str(res["reason"])
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
