"""BatPy: виконує bat-файли Windows, які запускають Python-скрипти.

Команди bat виконує цей модуль, а скрипти .py запускаються у вбудованому Python.
"""
import ast
import datetime
import fnmatch
import io
import os
import random
import re
import runpy
import shutil
import sys
import threading
import time
import traceback

PCT = "\x01"  # знак %, який лишився після %% (потрібен для змінних циклу for)
PYTHONS = {"python", "python3", "py", "pythonw", "python.exe", "python3.exe",
           "py.exe", "pythonw.exe"}
SPECIAL = " &()[]{}^=;!'+,`~"


class BatError(Exception):
    pass


class NeedMore(Exception):
    """Блок у дужках ще не закінчився, потрібен наступний рядок."""


class Goto(Exception):
    def __init__(self, label):
        super().__init__(label)
        self.label = label


class ExitFrame(Exception):
    pass


class ExitAll(Exception):
    pass


# ---------------------------------------------------------------- шляхи

def win_path(p):
    """Перетворює шлях Windows на шлях Android."""
    p = p.replace('"', "").strip()
    if re.match(r"^[A-Za-z]:([\\/]|$)", p):
        raise BatError("Шлях «%s» веде на диск Windows, на телефоні його немає. "
                       "Поклади файл поруч зі скриптом і впиши лише назву." % p)
    return fix_case(p.replace("\\", "/"))


def fix_case(p):
    """Windows не розрізняє великі й малі літери в назвах, тож шукаємо так само."""
    if not p or os.path.lexists(p):
        return p
    cur = "/" if p.startswith("/") else ""
    parts = [x for x in p.split("/") if x]
    for i, part in enumerate(parts):
        nxt = os.path.join(cur, part)
        if not os.path.lexists(nxt):
            try:
                names = os.listdir(cur or ".")
            except OSError:
                names = []
            hit = [n for n in names if n.lower() == part.lower()]
            if not hit:
                return os.path.join(cur, *parts[i:])
            nxt = os.path.join(cur, hit[0])
        cur = nxt
    return cur


def has_wild(s):
    return "*" in s or "?" in s


def match(name, pattern):
    if pattern == "*.*":
        return True
    pattern = pattern.replace("[", "[[]")
    return fnmatch.fnmatchcase(name.lower(), pattern.lower())


def wild(pattern, dirs=False):
    """Список файлів (або папок) за маскою на зразок gfx/*.bin."""
    folder, mask = os.path.split(pattern)
    folder = fix_case(folder)
    try:
        names = sorted(os.listdir(folder or "."), key=str.lower)
    except OSError:
        return []
    out = []
    for n in names:
        full = os.path.join(folder, n)
        if match(n, mask) and os.path.isdir(full) == dirs:
            out.append(full)
    return out


def split_args(s):
    """Ділить рядок на аргументи. Лапки залишаються на місці."""
    return re.findall(r'(?:[^\s"]|"[^"]*(?:"|$))+', s)


def unquote(s):
    return s.replace('"', "")


def quote(s):
    return '"%s"' % s if any(c in SPECIAL for c in s) else s


def modify(value, mods):
    """Модифікатори %~dpnx1."""
    value = value.strip()
    if len(value) > 1 and value[0] == value[-1] == '"':
        value = value[1:-1]
    if not mods or not value:
        return value
    full = os.path.abspath(fix_case(value.replace("\\", "/")))
    if "z" in mods:
        return str(os.path.getsize(full)) if os.path.isfile(full) else ""
    if "t" in mods:
        if not os.path.exists(full):
            return ""
        return datetime.datetime.fromtimestamp(
            os.path.getmtime(full)).strftime("%d.%m.%Y %H:%M")
    if "a" in mods:
        return ""
    if "f" in mods or set(mods) == {"s"}:
        return full
    stem, ext = os.path.splitext(os.path.basename(full))
    out = ""
    if "p" in mods:
        out += os.path.dirname(full).rstrip("/") + "/"
    if "n" in mods:
        out += stem
    if "x" in mods:
        out += ext
    return out


def decode(data):
    """Bat-файли бувають у UTF-8, cp866 або cp1251, тож вгадуємо."""
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le")):
        if data.startswith(bom):
            return data[len(bom):].decode(enc, "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    letters = set("абвгґдеєжзиіїйклмнопрстуфхцчшщьюяыэъё")

    def score(t):
        return sum(1 for c in t if c in letters) - \
            2 * sum(1 for c in t if ord(c) > 127 and c.lower() not in letters)
    return max((data.decode(e, "replace") for e in ("cp1251", "cp866")), key=score)


# ---------------------------------------------------------------- розбір

class Parser:
    def __init__(self, text):
        self.t = text
        self.i = 0

    def ws(self, nl=False):
        chars = " \t,;=\n" if nl else " \t,;="
        while self.i < len(self.t) and self.t[self.i] in chars:
            self.i += 1

    def peek(self, s):
        return self.t.startswith(s, self.i)

    def word(self, w):
        m = re.compile(re.escape(w) + r"(?![\w.\\-])", re.I).match(self.t, self.i)
        if m:
            self.i = m.end()
        return bool(m)

    def program(self):
        return self.seq(0, True)

    def seq(self, depth, multiline):
        out = []
        while True:
            self.ws(multiline)
            if self.i >= len(self.t):
                if depth and multiline:
                    raise NeedMore()
                break
            if self.t[self.i] == ")":
                if depth:
                    break
                self.i += 1  # зайва дужка: Windows її теж ігнорує
                continue
            if self.t[self.i] == "\n":
                break
            if self.t[self.i] == "&":
                self.i += 1
                continue
            out.append(self.chain(depth))
        return ("seq", out)

    def chain(self, depth):
        left = self.pipe(depth)
        while True:
            self.ws()
            if self.peek("&&"):
                op = "and"
            elif self.peek("||"):
                op = "or"
            else:
                return left
            self.i += 2
            left = (op, left, self.pipe(depth))

    def pipe(self, depth):
        items = [self.command(depth)]
        while True:
            self.ws()
            if self.peek("|") and not self.peek("||"):
                self.i += 1
                items.append(self.command(depth))
            else:
                break
        return items[0] if len(items) == 1 else ("pipe", items)

    def body(self, depth):
        self.ws()
        if self.i >= len(self.t):
            raise BatError("Після if, for або else немає команди")
        if self.peek("(") or self.peek("@("):
            return self.command(depth)
        return self.seq(depth, False)

    def command(self, depth):
        self.ws()
        while self.peek("@"):
            self.i += 1
            self.ws()
        if self.peek("("):
            self.i += 1
            node = self.seq(depth + 1, True)
            self.i += 1
            redirs = []
            while True:
                self.ws()
                m = re.compile(r"([0-9]?)(>>|>|<)").match(self.t, self.i)
                if not m:
                    break
                self.i = m.end()
                redirs.append(self.redirect(m))
            return ("redir", node, redirs) if redirs else node
        if self.peek(":") or self.word("rem"):
            while self.i < len(self.t) and self.t[self.i] != "\n":
                self.i += 1
            return ("seq", [])
        if self.word("if"):
            return self.if_(depth)
        if self.word("for"):
            return self.for_(depth)
        return self.simple(depth)

    def redirect(self, m):
        if self.peek("&"):
            self.i += 2
            return (m.group(1), "&", self.t[self.i - 1])
        self.ws()
        m2 = re.compile(r'(?:"[^"\n]*"|[^\s"&|<>)])+').match(self.t, self.i)
        if not m2:
            raise BatError("Після знака > або < немає назви файла")
        self.i = m2.end()
        return (m.group(1), m.group(2), m2.group())

    def simple(self, depth):
        out, redirs, q = [], [], False
        t = self.t
        while self.i < len(t):
            c = t[self.i]
            if c == "\n":
                break
            if c == '"':
                q = not q
            elif not q:
                if c == "^":
                    self.i += 1
                    if self.i < len(t) and t[self.i] != "\n":
                        out.append(t[self.i])
                        self.i += 1
                    continue
                if c in "&|" or (c == ")" and depth):
                    break
                if c in "<>":
                    fd = ""
                    if out and out[-1] in "012" and (len(out) < 2 or out[-2] in " \t"):
                        fd = out.pop()
                    m = re.compile(r"()(>>|>|<)").match(t, self.i)
                    self.i = m.end()
                    r = self.redirect(m)
                    redirs.append((fd, r[1], r[2]))
                    continue
            out.append(c)
            self.i += 1
        node = ("cmd", "".join(out))
        return ("redir", node, redirs) if redirs else node

    def operand(self):
        self.ws()
        m = re.compile(r'(?:"[^"\n]*"|(?!==)[^\s"])+').match(self.t, self.i)
        if not m:
            raise BatError("Не можу розібрати умову if")
        self.i = m.end()
        return m.group()

    def if_(self, depth):
        icase = neg = False
        while True:
            self.ws()
            if self.word("/i"):
                icase = True
            elif self.word("not"):
                neg = True
            else:
                break
        for kind in ("exist", "defined", "errorlevel"):
            if self.word(kind):
                cond = (kind, self.operand())
                break
        else:
            a = self.operand()
            while self.i < len(self.t) and self.t[self.i] in " \t":
                self.i += 1
            if self.peek("=="):
                self.i += 2
                op = "=="
            else:
                op = self.operand().lower()
                if op not in ("equ", "neq", "lss", "leq", "gtr", "geq"):
                    raise BatError("Не розумію умову if: «%s»" % op)
            cond = (op, a, self.operand())
        then = self.body(depth)
        save = self.i
        self.ws()
        other = None
        if self.word("else"):
            other = self.body(depth)
        else:
            self.i = save
        return ("if", icase, neg, cond, then, other)

    def for_(self, depth):
        mode = opts = ""
        self.ws()
        m = re.compile(r"/([lrdf])\b", re.I).match(self.t, self.i)
        if m:
            mode = m.group(1).lower()
            self.i = m.end()
            self.ws()
            if mode in "rf" and not self.peek(PCT):
                opts = self.operand()
                self.ws()
        m = re.compile(PCT + r"(\S)\s+in\s*\(", re.I).match(self.t, self.i)
        if not m:
            raise BatError("Не можу розібрати цикл for. Він має виглядати так: "
                           "for %%i in (*.bin) do команда")
        self.i = m.end()
        start, q = self.i, False
        while self.i < len(self.t) and (q or self.t[self.i] != ")"):
            if self.t[self.i] in "\"'":
                # у '...' та "..." дужки не рахуються
                end = self.t.find(self.t[self.i], self.i + 1)
                if end > 0:
                    self.i = end
            self.i += 1
        if self.i >= len(self.t):
            raise NeedMore()
        items = self.t[start:self.i]
        self.i += 1
        self.ws()
        if not self.word("do"):
            if self.t.find("do", self.i) < 0 and self.i >= len(self.t):
                raise NeedMore()
            raise BatError("У циклі for немає слова do")
        return ("for", mode, opts, m.group(1), items, self.body(depth))


# ---------------------------------------------------------------- виконання

class Frame:
    def __init__(self, path, lines, args):
        self.path, self.lines, self.args = path, lines, args


class Null(io.TextIOBase):
    encoding = "utf-8"

    @property
    def buffer(self):
        return io.BytesIO()

    def writable(self):
        return True

    def write(self, s):
        return len(s)


class Interp:
    def __init__(self, bridge):
        self.bridge = bridge
        self.env = {k.upper(): (k, v) for k, v in os.environ.items()}
        self.err = 0
        self.echo = True
        self.delayed = False
        self.locals = []
        self.dirs = []
        self.forvars = {}
        self.frame = None

    # ---- змінні

    def get(self, name):
        n = name.upper()
        if n in self.env:
            return self.env[n][1]
        now = datetime.datetime.now()
        return {"CD": os.getcwd, "ERRORLEVEL": lambda: str(self.err),
                "DATE": lambda: now.strftime("%d.%m.%Y"),
                "TIME": lambda: now.strftime("%H:%M:%S.") + "%02d" % (now.microsecond // 10000),
                "RANDOM": lambda: str(random.randrange(32768)),
                "OS": lambda: "Android"}.get(n, lambda: None)()

    def setvar(self, name, value):
        if value:
            self.env[name.upper()] = (name, value)
        else:
            self.env.pop(name.upper(), None)

    def lookup(self, expr):
        """Значення для name, name:a=b, name:~1,2."""
        val = self.get(expr)
        if val is not None or ":" not in expr:
            return val or ""
        name, op = expr.split(":", 1)
        val = self.get(name) or ""
        m = re.match(r"~\s*(-?\d+)?(?:\s*,\s*(-?\d+))?$", op)
        if m:
            a = int(m.group(1) or 0)
            a = max(len(val) + a, 0) if a < 0 else a
            if m.group(2) is None:
                return val[a:]
            n = int(m.group(2))
            return val[a:n] if n < 0 else val[a:a + n]
        if "=" in op and val:
            old, new = op.split("=", 1)
            if old.startswith("*") and len(old) > 1:
                k = val.lower().find(old[1:].lower())
                return val if k < 0 else new + val[k + len(old) - 1:]
            if old:
                return re.sub(re.escape(old), lambda _: new, val, flags=re.I)
        return val

    def arg(self, n):
        if n == 0:
            return self.frame.path
        a = self.frame.args
        return a[n - 1] if n <= len(a) else ""

    def expand(self, s):
        out, i = [], 0
        while i < len(s):
            c = s[i]
            if c != "%":
                out.append(c)
                i += 1
                continue
            if s[i + 1:i + 2] == "%":
                out.append(PCT)
                i += 2
                continue
            m = re.compile(r"%(?:(\*)|(\d)|~([a-zA-Z]*)(\d))").match(s, i)
            if m and self.frame:
                if m.group(1):
                    out.append(" ".join(self.frame.args))
                elif m.group(2):
                    out.append(self.arg(int(m.group(2))))
                else:
                    out.append(modify(self.arg(int(m.group(4))), m.group(3).lower()))
                i = m.end()
                continue
            j = s.find("%", i + 1)
            if j < 0 or "\n" in s[i:j]:
                i += 1
                continue
            out.append(self.lookup(s[i + 1:j]))
            i = j + 1
        return "".join(out)

    def subst(self, s):
        """Підставляє змінні циклу for і !змінні!."""
        out, i = [], 0
        while i < len(s):
            if s[i] != PCT:
                out.append(s[i])
                i += 1
                continue
            i += 1
            if s[i:i + 1] == "~":
                k, best = i + 1, None
                while k < len(s):
                    if s[k] in self.forvars:
                        best = k
                    if s[k].lower() not in "fdpnxsatz":
                        break
                    k += 1
                if best is not None:
                    out.append(modify(self.forvars[s[best]], s[i + 1:best].lower()))
                    i = best + 1
                    continue
            elif s[i:i + 1] and s[i] in self.forvars:
                out.append(self.forvars[s[i]])
                i += 1
                continue
            out.append("%")
        s = "".join(out)
        if self.delayed:
            s = re.sub(r"!([^!\n]+)!", lambda m: self.lookup(m.group(1)), s)
        return s

    # ---- файли bat

    def run_file(self, path, args):
        with open(path, "rb") as f:
            lines = decode(f.read()).replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self.run_frame(Frame(os.path.abspath(path), lines, args), 0)

    def run_frame(self, frame, pc):
        if self.frame is not None and self.depth > 100:
            raise BatError("Скрипт викликає сам себе занадто багато разів")
        old, depth = self.frame, len(self.locals)
        self.frame = frame
        self.depth += 1
        try:
            while pc < len(frame.lines):
                try:
                    pc = self.step(pc)
                except Goto as g:
                    if g.label == "eof":
                        break
                    pc = self.find_label(g.label)
        except ExitFrame:
            pass
        finally:
            while len(self.locals) > depth:
                self.endlocal()
            self.frame = old
            self.depth -= 1

    depth = 0

    def find_label(self, label):
        for i, line in enumerate(self.frame.lines):
            m = re.match(r"\s*:([^\s:+&|<>]+)", line)
            if m and m.group(1).lower() == label:
                return i + 1
        raise BatError("Не знайдено мітку :%s" % label)

    def step(self, pc):
        check(self.bridge)
        lines, start = self.frame.lines, pc
        raw = lines[pc]
        pc += 1
        if not raw.strip() or raw.lstrip().startswith(":"):
            return pc
        try:
            while True:
                while re.search(r"(?<!\^)(\^\^)*\^$", raw) and pc < len(lines):
                    raw = raw[:-1] + lines[pc].lstrip()
                    pc += 1
                try:
                    node = Parser(self.expand(raw)).program()
                    break
                except NeedMore:
                    if pc >= len(lines):
                        raise BatError("Не закрита дужка: бракує )")
                    raw += "\n" + lines[pc]
                    pc += 1
            if self.echo and not raw.lstrip().startswith("@"):
                print("\n%s>%s" % (os.getcwd(), self.expand(raw).replace(PCT, "%")))
            self.exec(node)
        except BatError as e:
            if getattr(e, "located", False):
                raise
            e2 = BatError("%s, рядок %d: %s" % (
                os.path.basename(self.frame.path), start + 1, e))
            e2.located = True
            raise e2 from None
        return pc

    def exec_text(self, text):
        self.exec(Parser(text.replace("%", PCT)).program())

    def exec(self, node):
        check(self.bridge)
        kind = node[0]
        if kind == "seq":
            for n in node[1]:
                self.exec(n)
        elif kind == "cmd":
            self.simple(self.subst(node[1]).lstrip())
        elif kind == "and":
            self.exec(node[1])
            if self.err == 0:
                self.exec(node[2])
        elif kind == "or":
            self.exec(node[1])
            if self.err != 0:
                self.exec(node[2])
        elif kind == "pipe":
            data = None
            for n in node[1][:-1]:
                data = self.capture(n, data)
            self.with_stdin(data, node[1][-1])
        elif kind == "redir":
            self.redirected(node[1], node[2])
        elif kind == "if":
            _, icase, neg, cond, then, other = node
            if self.test(cond, icase) != neg:
                self.exec(then)
            elif other:
                self.exec(other)
        elif kind == "for":
            self.loop(*node[1:])

    def capture(self, node, data=None):
        buf = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="", write_through=True)
        old, sys.stdout = sys.stdout, buf
        try:
            self.with_stdin(data, node)
        finally:
            sys.stdout = old
        buf.flush()
        return buf.buffer.getvalue()

    def with_stdin(self, data, node):
        old = sys.stdin
        if data is not None:
            sys.stdin = io.TextIOWrapper(io.BytesIO(data), encoding="utf-8", errors="replace")
        try:
            self.exec(node)
        finally:
            sys.stdin = old

    def redirected(self, node, redirs):
        old = sys.stdin, sys.stdout, sys.stderr
        files = []
        try:
            for fd, op, target in redirs:
                if op == "&":
                    if (fd or "1") == "2":
                        sys.stderr = sys.stdout
                    else:
                        sys.stdout = sys.stderr
                    continue
                name = unquote(self.subst(target))
                if name.lower() == "nul":
                    f = io.StringIO() if op == "<" else Null()
                else:
                    f = open(win_path(name), {">": "w", ">>": "a", "<": "r"}[op],
                             encoding="utf-8", errors="replace")
                    files.append(f)
                if op == "<":
                    sys.stdin = f
                elif fd == "2":
                    sys.stderr = f
                else:
                    sys.stdout = f
            self.exec(node)
        except OSError as e:
            self.fail(e)
        finally:
            sys.stdin, sys.stdout, sys.stderr = old
            for f in files:
                f.close()

    def test(self, cond, icase):
        op = cond[0]
        a = self.subst(cond[1])
        if op == "exist":
            p = win_path(a)
            if has_wild(p):
                return bool(wild(p) or wild(p, True))
            return os.path.exists(p)
        if op == "defined":
            return self.get(a) is not None
        if op == "errorlevel":
            return self.err >= int(a)
        b = self.subst(cond[2])
        if op == "==":
            return a.lower() == b.lower() if icase else a == b
        try:
            x, y = int(a, 0), int(b, 0)
        except ValueError:
            x, y = (a.lower(), b.lower()) if icase else (a, b)
        return {"equ": x == y, "neq": x != y, "lss": x < y,
                "leq": x <= y, "gtr": x > y, "geq": x >= y}[op]

    def loop(self, mode, opts, var, items, body):
        saved = self.forvars
        items = self.subst(items)
        try:
            for values in self.values(mode, self.subst(opts), items):
                self.forvars = dict(saved)
                for k, v in enumerate(values):
                    self.forvars[chr(ord(var) + k)] = v
                self.exec(body)
        finally:
            self.forvars = saved

    def values(self, mode, opts, items):
        if mode == "l":
            nums = [int(x) for x in re.split(r"[\s,;]+", items.strip())]
            if len(nums) != 3:
                raise BatError("У for /L треба три числа: (початок,крок,кінець)")
            a, step, end = nums
            while step == 0 or (a <= end if step > 0 else a >= end):
                yield [str(a)]
                a += step
            return
        if mode == "f":
            yield from self.for_f(unquote(opts), items.strip())
            return
        parts = re.findall(r'(?:"[^"]*"|[^\s,;="])+', items)
        if mode == "r":
            root = os.path.abspath(win_path(opts) if opts else ".")
            for folder, sub, names in os.walk(root):
                sub.sort(key=str.lower)
                for p in map(unquote, parts):
                    if has_wild(p):
                        for n in sorted(names, key=str.lower):
                            if match(n, p):
                                yield [os.path.join(folder, n)]
                    else:
                        yield [os.path.join(folder, p)]
            return
        for p in parts:
            if has_wild(p):
                for n in wild(win_path(p), mode == "d"):
                    yield [n]
            else:
                yield [p]

    def for_f(self, opts, items):
        back = "usebackq" in opts.lower()
        delims, tokens, skip, eol = " \t", "1", 0, ";"
        m = re.search(r"delims=(.*)$", opts, re.I)
        if m:
            delims = m.group(1)
            m2 = re.search(r"\s(tokens=|skip=|eol=|usebackq).*$", delims, re.I)
            if m2:
                delims = delims[:m2.start()]
        m = re.search(r"tokens=([\d,\-*]+)", opts, re.I)
        if m:
            tokens = m.group(1)
        m = re.search(r"skip=(\d+)", opts, re.I)
        if m:
            skip = int(m.group(1))
        m = re.search(r"eol=(\S)", opts, re.I)
        if m:
            eol = m.group(1)
        cq, sq = ("`", "'") if back else ("'", '"')
        if len(items) > 1 and items[0] == items[-1] == cq:
            # всередині '...' знаки > | & пишуть як ^> ^| ^&
            cmd = re.sub(r'("[^"]*")|\^(.)', lambda m: m.group(1) or m.group(2), items[1:-1])
            data = decode(self.capture(Parser(cmd.replace("%", PCT)).program()))
        elif len(items) > 1 and items[0] == items[-1] == sq:
            data = items[1:-1]
        else:
            data = ""
            for p in re.findall(r'"[^"]*"|\S+', items):
                try:
                    with open(win_path(p), "rb") as f:
                        data += decode(f.read()) + "\n"
                except OSError as e:
                    self.fail(e)
                    return
        want, rest = [], False
        for t in tokens.replace("*", ",*").split(","):
            if t == "*":
                rest = True
            elif "-" in t:
                a, b = t.split("-")
                want += range(int(a), int(b) + 1)
            elif t:
                want.append(int(t))
        for line in data.replace("\r", "").split("\n")[skip:]:
            if not line or line.startswith(eol):
                continue
            if not delims:
                yield [line]
                continue
            cls = "[%s]" % re.escape(delims)
            spans = [m.span() for m in re.finditer("[^%s]+" % re.escape(delims), line)]
            out = [line[slice(*spans[n - 1])] if n <= len(spans) else "" for n in want]
            if rest:
                n = max(want, default=0)
                out.append(line[spans[n][0]:] if n < len(spans) else "")
            if any(out):
                yield out

    # ---- команди

    def fail(self, e, code=1):
        if isinstance(e, FileNotFoundError):
            e = "Не знайдено: %s" % e.filename
        elif isinstance(e, PermissionError):
            e = "Немає доступу: %s" % e.filename
        elif isinstance(e, OSError):
            e = "%s: %s" % (e.strerror, e.filename)
        print(e, file=sys.stderr)
        self.err = code

    def simple(self, text):
        if not text:
            return
        m = re.match(r'"([^"]+)"|[^\s"]+', text)
        if not m:
            raise BatError("Не розумію команду: %s" % text)
        first = m.group(1) or m.group()
        rest = text[m.end():]
        low = first.lower().replace("\\", "/")
        if os.path.basename(low) in PYTHONS:
            return self.python(split_args(rest))
        if low.endswith((".py", ".pyw", ".bat", ".cmd")):
            return self.launch(first, rest)
        # echo.  cd..  del/q  та подібні злиті форми
        m2 = re.match(r"(echo)(?=[.:(/\\+,;=\[\]]|$)|(cd|chdir)(?=[.\\/]|$)|([a-z]+3?)(?=/|$)", low)
        name = m2.group(1) or m2.group(2) or m2.group(3) if m2 else ""
        fn = getattr(self, "do_" + name, None) if name else None
        if fn:
            try:
                fn(text[len(name):])
            except OSError as e:
                self.fail(e)
            except shutil.Error as e:
                self.fail(e)
            return
        for ext in (".bat", ".cmd", ".py"):
            if os.path.isfile(fix_case(first.replace("\\", "/") + ext)):
                return self.launch(first + ext, rest)
        if low.endswith(".exe") or os.path.isfile(fix_case(low + ".exe")):
            self.fail("«%s» це програма Windows, на Android вона не запуститься." % first, 9009)
        else:
            self.fail("Команда «%s» не підтримується або файл не знайдено." % first, 9009)

    def launch(self, name, rest, call=False):
        path = win_path(name)
        if not os.path.isfile(path):
            return self.fail("Не знайдено файл: %s" % name, 9009)
        args = split_args(rest)
        if path.lower().endswith((".py", ".pyw")):
            return self.python([quote(path)] + args)
        self.run_file(path, args)
        if not call:
            raise ExitFrame()  # bat без call не повертається назад, як у Windows

    def python(self, args):
        i = 0
        while i < len(args) and args[i].startswith("-") and args[i] not in ("-", "-c", "-m"):
            if args[i] in ("-V", "--version"):
                print("Python " + sys.version.split()[0])
                self.err = 0
                return
            i += 2 if args[i] in ("-X", "-W") else 1
        args = args[i:]
        if not args:
            return self.fail("Після python треба вказати скрипт, наприклад: python unpack.py")
        head = unquote(args[0])
        if head == "-c":
            argv = [unquote(a) for a in args[1:]]
            target = ("code", argv[0] if argv else "")
            argv = ["-c"] + argv[1:]
        elif head == "-m":
            argv = [self.to_arg(a) for a in args[1:]]
            target = ("module", argv[0] if argv else "")
        else:
            path = win_path(head)
            if not os.path.isfile(path):
                return self.fail("Не знайдено скрипт: %s" % head, 2)
            argv = [path] + [self.to_arg(a) for a in args[1:]]
            target = ("file", path)
        if target[1] == "pip":
            return self.simple("pip " + " ".join(args[2:]))
        self.err = run_python(target, argv, self)

    @staticmethod
    def to_arg(a):
        a = unquote(a)
        if re.match(r"^[A-Za-z]:\\", a):
            return win_path(a)
        a = a.replace("\\", "/")
        return fix_case(a) if "/" in a or "." in a else a

    def do_pip(self, rest):
        args = [unquote(a) for a in split_args(rest)]
        if args and args[0] in ("--version", "-V"):
            print("pip (вбудований у BatPy)")
            self.err = 0
            return
        action, args = (args[0], args[1:]) if args else ("", [])
        names, i = [], 0
        while i < len(args):
            if args[i] in ("-r", "--requirement") and i + 1 < len(args):
                i += 1
                with open(win_path(args[i]), "rb") as f:
                    lines = decode(f.read()).splitlines()
                names += [x.split("#")[0].strip() for x in lines]
            elif not args[i].startswith("-"):
                names.append(args[i])
            i += 1
        names = [re.match(r"[\w.-]*", n).group() for n in names]
        names = [n for n in names if n and n.lower() not in ("pip", "setuptools", "wheel")]
        missing = [n for n in names if not has_library(n)]
        if action in ("install", "show") and not missing:
            for n in names:
                print("Бібліотека %s вже є" % n)
            self.err = 0
            return
        self.fail("%spip на телефоні не працює. Бібліотеки додаються під час збирання "
                  "застосунку: допиши назву у файл app/requirements.txt на GitHub."
                  % ("Немає бібліотеки %s. " % ", ".join(missing) if missing else ""))

    do_pip3 = do_pip

    def do_where(self, rest):
        flags, names = self.files(rest)
        found = True
        for n in map(unquote, names):
            low = n.lower()
            if low in PYTHONS or low in ("pip", "pip3", "pip.exe"):
                hits = [low if low.endswith(".exe") else low + ".exe"]
            else:
                p = win_path(n)
                hits = wild(p) if has_wild(p) else \
                    [q for q in (fix_case(p + e) for e in ("", ".bat", ".cmd"))
                     if os.path.isfile(q)]
                hits = [os.path.abspath(h) for h in hits]
            found = found and bool(hits)
            if "/q" not in flags:
                for h in hits:
                    print(h)
                if not hits:
                    print("Не знайдено: %s" % n, file=sys.stderr)
        self.err = 0 if found and names else 1

    def do_findstr(self, rest):
        self.filter(rest, True)

    def do_find(self, rest):
        self.filter(rest, False)

    def filter(self, rest, many):
        flags, paths, want = "", [], []
        for a in split_args(rest):
            if re.match(r"(?i)/c:", a):
                want.append(unquote(a[3:]))
            elif re.match(r"^(/[a-zA-Z])+$", a):
                flags += a.lower()
            elif not want:
                want = unquote(a).split() if many else [unquote(a)]
            else:
                paths.append(win_path(a))
        flag = re.I if "/i" in flags else 0
        regex = many and "/l" not in flags
        rules = [re.compile(w if regex else re.escape(w), flag) for w in want]
        if paths:
            text = ""
            for p in paths:
                for h in wild(p) if has_wild(p) else [p]:
                    with open(h, "rb") as f:
                        text += decode(f.read()) + "\n"
        else:
            text = sys.stdin.read() if not isinstance(sys.stdin, ScreenIn) else ""
        hits = [x for x in text.splitlines()
                if any(r.search(x) for r in rules) != ("/v" in flags)]
        if "/c" in flags and not many:
            print(len(hits))
        else:
            for x in hits:
                print(x)
        self.err = 0 if hits else 1

    def do_echo(self, rest):
        if rest[:1] in tuple(".:(/\\+,;=[]"):
            print(rest[1:])
            return
        s = rest.strip().lower()
        if s in ("on", "off"):
            self.echo = s == "on"
        elif not s:
            print("Режим echo: " + ("увімкнено" if self.echo else "вимкнено"))
        else:
            print(rest[1:])

    def do_set(self, rest):
        s = rest.lstrip()
        low = s.lower()
        if low.startswith("/a"):
            return self.set_a(s[2:].strip())
        ask = low.startswith("/p")
        if ask:
            s = s[2:].lstrip()
        if s.startswith('"'):
            end = s.rfind('"')
            s = s[1:end] if end > 0 else s[1:]
        if "=" not in s:
            hits = sorted(v for k, v in self.env.items() if k.startswith(s.strip().upper()))
            for k, v in hits:
                print("%s=%s" % (k, v))
            self.err = 0 if hits else 1
            return
        name, value = s.split("=", 1)
        if ask:
            print(unquote(value), end="", flush=True)
            line = sys.stdin.readline().rstrip("\r\n")
            if name and line:
                self.setvar(name, line)
            self.err = 0 if line else 1
        else:
            self.setvar(name, value)

    def set_a(self, s):
        for part in unquote(s).split(","):
            m = re.match(r"\s*([A-Za-z_]\w*)\s*(<<|>>|[-+*/%&|^])?=(?!=)(.*)$", part, re.S)
            expr = m.group(3) if m else part
            try:
                val = self.calc(expr)
                if m:
                    if m.group(2):
                        val = self.calc("(%s)%s(%d)" % (m.group(1), m.group(2), val))
                    self.setvar(m.group(1), str(val))
            except (SyntaxError, ValueError, ZeroDivisionError, TypeError):
                return self.fail("Помилка в обчисленні: %s" % part)
        self.err = 0

    def calc(self, expr):
        def num(m):
            t = m.group()
            if t[0].isdigit():
                if re.match(r"0[xX]", t):
                    return str(int(t, 16))
                return str(int(t, 8)) if len(t) > 1 and t[0] == "0" else str(int(t))
            return "(%d)" % int(self.get(t) or "0", 0)
        tree = ast.parse(re.sub(r"\w+", num, expr).strip(), mode="eval")

        def tdiv(a, b):
            q = abs(a) // abs(b)
            return q if (a < 0) == (b < 0) else -q
        ops = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
               ast.Mult: lambda a, b: a * b, ast.Div: tdiv,
               ast.Mod: lambda a, b: a - b * tdiv(a, b),
               ast.BitAnd: lambda a, b: a & b, ast.BitOr: lambda a, b: a | b,
               ast.BitXor: lambda a, b: a ^ b,
               ast.LShift: lambda a, b: a << (b & 31), ast.RShift: lambda a, b: a >> (b & 31)}

        def ev(n):
            if isinstance(n, ast.Constant) and isinstance(n.value, int):
                return n.value
            if isinstance(n, ast.BinOp) and type(n.op) in ops:
                return ops[type(n.op)](ev(n.left), ev(n.right))
            if isinstance(n, ast.UnaryOp):
                v = ev(n.operand)
                return {ast.USub: -v, ast.UAdd: v, ast.Invert: ~v,
                        ast.Not: int(not v)}[type(n.op)]
            raise ValueError("вираз")
        v = ev(tree.body) & 0xFFFFFFFF
        return v - (1 << 32) if v >> 31 else v

    def do_goto(self, rest):
        raise Goto(rest.strip().lstrip(":").split()[0].lower() if rest.strip(" :") else "")

    def do_call(self, rest):
        s = self.expand(rest.strip()).replace(PCT, "%")
        if s.startswith(":"):
            parts = split_args(s)
            label = parts[0][1:].lower()
            if label == "eof":
                return
            f = self.frame
            self.run_frame(Frame(f.path, f.lines, parts[1:]), self.find_label(label))
            return
        m = re.match(r'"([^"]+)"|\S+', s)
        if not m:
            return
        name = m.group(1) or m.group()
        for ext in ("", ".bat", ".cmd"):
            if (name + ext).lower().endswith((".bat", ".cmd")):
                if os.path.isfile(fix_case((name + ext).replace("\\", "/"))):
                    return self.launch(name + ext, s[m.end():], call=True)
        self.simple(s)

    def do_exit(self, rest):
        parts = rest.lower().split()
        for p in parts:
            if re.match(r"-?\d+$", p):
                self.err = int(p)
        raise ExitFrame() if "/b" in parts else ExitAll()

    def do_setlocal(self, rest):
        self.locals.append((dict(self.env), self.delayed, os.getcwd()))
        low = rest.lower()
        if "enabledelayedexpansion" in low:
            self.delayed = True
        elif "disabledelayedexpansion" in low:
            self.delayed = False

    def endlocal(self):
        if self.locals:
            self.env, self.delayed, cwd = self.locals.pop()
            os.chdir(cwd)

    def do_endlocal(self, rest):
        self.endlocal()

    def do_cd(self, rest):
        s = re.sub(r"^\s*/d\b", "", rest, flags=re.I).strip()
        if not s:
            print(os.getcwd())
            return
        os.chdir(win_path(s))
        self.err = 0

    do_chdir = do_cd

    def do_pushd(self, rest):
        self.dirs.append(os.getcwd())
        if rest.strip():
            os.chdir(win_path(rest))

    def do_popd(self, rest):
        if self.dirs:
            os.chdir(self.dirs.pop())

    @staticmethod
    def files(rest):
        """Повертає (ключі, шляхи)."""
        flags, paths = "", []
        for a in split_args(rest):
            if re.match(r"^(/-?[a-zA-Z](:[^/]*)?)+$", a):
                flags += a.lower()
            else:
                paths.append(a)
        return flags, paths

    def do_mkdir(self, rest):
        for p in self.files(rest)[1]:
            p = win_path(p)
            if os.path.exists(p):
                self.fail("Папка вже існує: %s" % p)
            else:
                os.makedirs(p)
                self.err = 0

    do_md = do_mkdir

    def do_rmdir(self, rest):
        flags, paths = self.files(rest)
        for p in map(win_path, paths):
            shutil.rmtree(p) if "/s" in flags else os.rmdir(p)
            self.err = 0

    do_rd = do_rmdir

    def do_del(self, rest):
        for p in map(win_path, self.files(rest)[1]):
            if os.path.isdir(p):
                p = os.path.join(p, "*")
            hits = wild(p) if has_wild(p) else [p] if os.path.exists(p) else []
            if not hits:
                self.fail("Не знайдено: %s" % p, 0)
            for h in hits:
                os.remove(h)
        self.err = 0

    do_erase = do_del

    def do_copy(self, rest):
        flags, paths = self.files(re.sub(r"\s*\+\s*", "+", rest))
        if not paths:
            return self.fail("Команді copy треба вказати файли")
        dst = win_path(paths[1]) if len(paths) > 1 else "."
        srcs = []
        for p in paths[0].split("+"):
            p = win_path(p)
            hits = wild(p) if has_wild(p) else [p]
            if not hits:
                return self.fail("Не знайдено: %s" % p)
            srcs += hits
        if "+" in paths[0]:
            data = []
            for s in srcs:
                with open(s, "rb") as f:
                    data.append(f.read())
            if len(paths) < 2:
                dst = srcs[0]
            with open(dst, "wb") as f:
                f.write(b"".join(data))
            n = 1
        else:
            if len(srcs) > 1 and not os.path.isdir(dst):
                return self.fail("Папки не існує: %s" % dst)
            for s in srcs:
                shutil.copyfile(s, os.path.join(dst, os.path.basename(s))
                                if os.path.isdir(dst) else dst)
            n = len(srcs)
        print("Скопійовано файлів: %d" % n)
        self.err = 0

    def do_xcopy(self, rest):
        flags, paths = self.files(rest)
        if len(paths) < 2:
            return self.fail("Команді xcopy треба вказати, звідки й куди копіювати")
        src, dst = win_path(paths[0]), win_path(paths[1])
        mask = "*"
        if not os.path.isdir(src):
            src, mask = os.path.split(src)
        n = 0
        for folder, sub, names in os.walk(src or "."):
            to = os.path.normpath(os.path.join(dst, os.path.relpath(folder, src or ".")))
            for name in names:
                if match(name, mask):
                    os.makedirs(to, exist_ok=True)
                    shutil.copyfile(os.path.join(folder, name), os.path.join(to, name))
                    n += 1
            if "/s" not in flags and "/e" not in flags:
                break
        print("Скопійовано файлів: %d" % n)
        self.err = 0 if n else 1

    def do_move(self, rest):
        paths = self.files(rest)[1]
        if len(paths) < 2:
            return self.fail("Команді move треба вказати, що й куди перемістити")
        src, dst = win_path(paths[0]), win_path(paths[1])
        hits = wild(src) if has_wild(src) else [src]
        if not hits:
            return self.fail("Не знайдено: %s" % src)
        if len(hits) > 1 and not os.path.isdir(dst):
            return self.fail("Папки не існує: %s" % dst)
        for h in hits:
            to = os.path.join(dst, os.path.basename(h)) if os.path.isdir(dst) else dst
            shutil.move(h, to)
        self.err = 0

    def do_ren(self, rest):
        paths = self.files(rest)[1]
        if len(paths) != 2:
            return self.fail("Команді ren треба дві назви: стара й нова")
        src, new = win_path(paths[0]), unquote(paths[1])
        hits = wild(src) if has_wild(src) else [src]
        for h in hits:
            stem, ext = os.path.splitext(os.path.basename(h))
            ns, dot, ne = new.rpartition(".")
            if not dot:
                ns, ne = new, ""
            name = ns.replace("*", stem) + (dot + ne.replace("*", ext[1:]) if dot else "")
            to = os.path.join(os.path.dirname(h), name)
            if os.path.exists(to) and to.lower() != h.lower():
                return self.fail("Файл уже існує: %s" % to)
            os.rename(h, to)
        self.err = 0 if hits else 1

    do_rename = do_ren

    def do_type(self, rest):
        for p in map(win_path, self.files(rest)[1]):
            for h in wild(p) if has_wild(p) else [p]:
                with open(h, "rb") as f:
                    sys.stdout.write(decode(f.read()).replace("\r\n", "\n"))
        self.err = 0

    def do_dir(self, rest):
        flags, paths = self.files(rest)
        p = win_path(paths[0]) if paths else "."
        folder, mask = (p, "*") if os.path.isdir(p) else os.path.split(p)
        n = 0
        for root, dirs, names in os.walk(folder or "."):
            rows = ([] if "/a:-d" in flags or "/a-d" in rest.lower() else sorted(dirs)) + \
                ([] if "/ad" in rest.lower() or "/a:d" in flags else sorted(names))
            for name in rows:
                if not match(name, mask):
                    continue
                n += 1
                full = os.path.join(root, name)
                if "/b" in flags:
                    print(os.path.abspath(full) if "/s" in flags else name)
                else:
                    size = "<ПАПКА>" if os.path.isdir(full) else str(os.path.getsize(full))
                    print("%12s  %s" % (size, name))
            if "/s" not in flags:
                break
        if not n:
            return self.fail("Файлів не знайдено")
        self.err = 0

    def do_fc(self, rest):
        paths = self.files(rest)[1]
        if len(paths) != 2:
            return self.fail("Команді fc треба два файли")
        with open(win_path(paths[0]), "rb") as f, open(win_path(paths[1]), "rb") as g:
            a, b = f.read(), g.read()
        if a == b:
            print("Файли однакові")
            self.err = 0
            return
        diff = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        self.fail("Файли різні. Перша відмінність на зміщенні 0x%X, розміри %d і %d байтів"
                  % (diff, len(a), len(b)))

    do_comp = do_fc

    def do_pause(self, rest):
        print("Натисни «Ввести», щоб продовжити...", flush=True)
        sys.stdin.readline()

    def do_timeout(self, rest):
        m = re.search(r"-?\d+", rest)
        self.sleep(int(m.group()) if m else 0)

    def do_ping(self, rest):
        m = re.search(r"-n\s+(\d+)", rest)  # ping -n 3 часто вживають як паузу
        self.sleep(int(m.group(1)) - 1 if m else 0)

    def sleep(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            check(self.bridge)
            time.sleep(0.05)

    def do_cls(self, rest):
        self.bridge.clear()

    def do_shift(self, rest):
        self.frame.args = self.frame.args[1:]

    def do_start(self, rest):
        s = rest.strip()
        s = re.sub(r'^"[^"]*"\s*', "", s)
        s = re.sub(r"^((/wait|/b|/min|/max|/i)\s+)+", "", s, flags=re.I)
        s = re.sub(r'^""\s*', "", s)
        if s:
            self.do_call(s)

    def do_cmd(self, rest):
        m = re.match(r"\s*/[ck]\s*(.*)$", rest, re.I | re.S)
        if m:
            s = m.group(1).strip()
            if s.startswith('"') and s.endswith('"') and s.count('"') != 2:
                s = s[1:-1]
            self.exec_text(s)

    def do_ver(self, rest):
        print("BatPy, Python " + sys.version.split()[0])

    def nothing(self, rest):
        pass

    do_title = do_color = do_mode = do_chcp = do_verify = do_path = do_prompt = nothing


# ---------------------------------------------------------------- Python-скрипти

def run_python(target, argv, interp):
    """Запускає скрипт так, ніби це окремий процес python."""
    kind, what = target
    folder = os.path.dirname(os.path.abspath(what)) if kind == "file" else os.getcwd()
    saved = (sys.argv, sys.path[:], os.getcwd(), dict(os.environ), os.system)
    before = set(sys.modules)
    sys.argv = argv
    sys.path.insert(0, folder)
    os.environ.clear()
    for name, value in interp.env.values():
        os.environ[name] = value

    def system(cmd):
        old = interp.err
        try:
            interp.exec_text(str(cmd))
            return interp.err
        except (ExitAll, ExitFrame):
            return interp.err
        except BatError as e:
            print(e, file=sys.stderr)
            return 1
        finally:
            interp.err = old
    os.system = system
    try:
        if kind == "file":
            runpy.run_path(what, run_name="__main__")
        elif kind == "module":
            runpy.run_module(what, run_name="__main__", alter_sys=True)
        else:
            exec(compile(what, "<string>", "exec"), {"__name__": "__main__"})
        return 0
    except SystemExit as e:
        if e.code is None:
            return 0
        if isinstance(e.code, int):
            return e.code
        print(e.code, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        raise
    except BaseException as e:
        show_error(e, what if kind == "file" else None)
        return 1
    finally:
        flush()
        sys.argv, sys.path[:], cwd, env, os.system = saved
        os.chdir(cwd)
        os.environ.clear()
        os.environ.update(env)
        # забуваємо модулі скрипта, щоб наступний запуск побачив твої правки
        roots = tuple({os.path.realpath(p) + os.sep for p in (folder, cwd)})
        for name in set(sys.modules) - before:
            f = getattr(sys.modules[name], "__file__", None)
            if f and os.path.realpath(f).startswith(roots):
                del sys.modules[name]


def has_library(name):
    import importlib.metadata
    import importlib.util
    try:
        importlib.metadata.version(name)
        return True
    except importlib.metadata.PackageNotFoundError:
        pass
    module = {"pillow": "PIL"}.get(name.lower(), name.replace("-", "_"))
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def show_error(e, script):
    tb = e.__traceback__
    if script:
        t = tb
        while t and t.tb_frame.f_code.co_filename != script:
            t = t.tb_next
        tb = t
    traceback.print_exception(type(e), e, tb)
    if isinstance(e, ModuleNotFoundError):
        if e.name in ("tkinter", "msvcrt", "winreg", "ctypes.wintypes"):
            hint = "Модуль %s є лише на комп'ютері, на Android він не працює." % e.name
        else:
            hint = ("У застосунку немає бібліотеки %s. Допиши її у файл "
                    "app/requirements.txt на GitHub і збери APK знову." % e.name)
        print("\nПідказка: " + hint, file=sys.stderr)


def flush():
    for s in (sys.stdout, sys.stderr):
        try:
            s.flush()
        except Exception:
            pass


# ---------------------------------------------------------------- зв'язок з екраном

def check(bridge):
    if bridge.isCancelled():
        raise KeyboardInterrupt()


class _Bytes(io.RawIOBase):
    def __init__(self, out):
        self.out = out

    def writable(self):
        return True

    def write(self, b):
        self.out.write(bytes(b).decode("utf-8", "replace"))
        return len(b)


class ScreenOut(io.TextIOBase):
    encoding = "utf-8"
    errors = "replace"

    def __init__(self, bridge):
        self.bridge = bridge
        self.buffer = _Bytes(self)

    def writable(self):
        return True

    def reconfigure(self, **kw):
        pass

    def write(self, s):
        check(self.bridge)
        if s:
            self.bridge.write(s)
        return len(s)


class ScreenIn(io.TextIOBase):
    encoding = "utf-8"

    def __init__(self, bridge):
        self.bridge = bridge

    def readable(self):
        return True

    def readline(self, size=-1):
        flush()
        line = self.bridge.readLine()
        if line is None:
            check(self.bridge)
            return ""
        return str(line) + "\n"


_thread = None


def run(path, args, bridge):
    """Головний вхід: path — файл .bat/.cmd/.py, args — файли через перенос рядка."""
    global _thread
    path = str(path)
    args = [quote(a) for a in str(args).split("\n") if a]
    old = sys.stdin, sys.stdout, sys.stderr
    sys.stdin, sys.stdout = ScreenIn(bridge), ScreenOut(bridge)
    sys.stderr = sys.stdout
    sys.dont_write_bytecode = True
    cwd = os.getcwd()
    it = Interp(bridge)
    _thread = threading.get_ident()
    try:
        os.chdir(os.path.dirname(os.path.abspath(path)))
        try:
            if path.lower().endswith((".py", ".pyw")):
                it.python([quote(path)] + args)
            else:
                it.run_file(path, args)
        except (ExitAll, ExitFrame):
            pass
        return it.err
    except KeyboardInterrupt:
        return -1
    except BatError as e:
        print("Помилка. %s" % e)
        return 1
    except Exception as e:
        print("Внутрішня помилка BatPy. Надішли цей текст розробнику:")
        traceback.print_exc()
        return 1
    finally:
        _thread = None
        sys.stdin, sys.stdout, sys.stderr = old
        try:
            os.chdir(cwd)
        except OSError:
            pass


def cancel():
    """Перериває скрипт, навіть якщо він нічого не друкує."""
    if _thread is None:
        return
    try:
        import ctypes
        ctypes.pythonapi.PyThreadState_SetAsyncExc(
            ctypes.c_ulong(_thread), ctypes.py_object(KeyboardInterrupt))
    except Exception:
        pass  # скрипт зупиниться, коли наступного разу щось надрукує


# ---------------------------------------------------------------- приклад

DEMO = {
    "test.bat": """@echo off
setlocal
echo Створюю тестову графіку...
python lz10.py demo original.bin || goto error
echo.
echo Запаковую...
python lz10.py pack original.bin packed.lz || goto error
echo.
echo Розпаковую...
python lz10.py unpack packed.lz unpacked.bin || goto error
echo.
fc /b original.bin unpacked.bin || goto error
echo Усе працює!
goto end
:error
echo Щось пішло не так, код %errorlevel%
:end
pause
""",
    "unpack.bat": """@echo off
rem Познач файли .lz у списку, а потім запусти цей bat
if "%~1"=="" (
    echo Спершу познач файли .lz, а потім запусти unpack.bat
    pause
    exit /b 1
)
for %%f in (%*) do (
    echo Файл: %%~nxf
    python "%~dp0lz10.py" unpack "%%~f" "%%~dpnf.bin"
)
pause
""",
    "lz10.py": '''"""Стиснення LZ77 (тип 0x10), яке часто трапляється в іграх для GBA і Nintendo DS."""
import sys


def unpack(src):
    if not src or src[0] != 0x10:
        sys.exit("Це не LZ77: перший байт має бути 0x10")
    size = int.from_bytes(src[1:4], "little")
    out, pos = bytearray(), 4
    while len(out) < size:
        flags = src[pos]
        pos += 1
        for bit in range(7, -1, -1):
            if len(out) >= size:
                break
            if flags >> bit & 1:
                a, b = src[pos], src[pos + 1]
                pos += 2
                back = ((a & 15) << 8 | b) + 1
                for _ in range((a >> 4) + 3):
                    out.append(out[-back])
            else:
                out.append(src[pos])
                pos += 1
    return bytes(out[:size])


def pack(data):
    out = bytearray(b"\\x10" + len(data).to_bytes(3, "little"))
    seen, i = {}, 0

    def remember(k):
        seen.setdefault(data[k:k + 3], []).append(k)

    while i < len(data):
        flags, chunk = 0, bytearray()
        for bit in range(7, -1, -1):
            if i >= len(data):
                break
            best, where = 0, 0
            for j in reversed(seen.get(data[i:i + 3], [])[-64:]):
                # зміщення 1 не беремо: таке не розпакує GBA прямо у відеопам'ять
                if i - j > 4096:
                    break
                if i - j < 2:
                    continue
                n = 0
                while n < 18 and i + n < len(data) and data[j + n] == data[i + n]:
                    n += 1
                if n > best:
                    best, where = n, i - j - 1
                    if n == 18:
                        break
            if best >= 3:
                flags |= 1 << bit
                chunk += bytes([(best - 3) << 4 | where >> 8, where & 255])
            else:
                best = 1
                chunk.append(data[i])
            for k in range(i, i + best):
                remember(k)
            i += best
        out.append(flags)
        out += chunk
    while len(out) % 4:
        out.append(0)
    return bytes(out)


def main():
    if len(sys.argv) < 3:
        sys.exit("Використання: python lz10.py unpack|pack вхідний вихідний")
    mode = sys.argv[1]
    if mode == "demo":
        result = bytes((x // 4 ^ y) & 255 for y in range(64) for x in range(128))
        target = sys.argv[2]
    else:
        target = sys.argv[3]
        with open(sys.argv[2], "rb") as f:
            src = f.read()
        result = unpack(src) if mode == "unpack" else pack(src)
        print(f"{len(src)} -> {len(result)} байтів")
    with open(target, "wb") as f:
        f.write(result)


if __name__ == "__main__":
    main()
''',
}


def make_demo(folder):
    """Створює папку з прикладом. Наявні файли не чіпає."""
    folder = str(folder)
    os.makedirs(folder, exist_ok=True)
    for name, text in DEMO.items():
        p = os.path.join(folder, name)
        if not os.path.exists(p):
            with open(p, "w", encoding="utf-8", newline="\r\n") as f:
                f.write(text)
    return folder
