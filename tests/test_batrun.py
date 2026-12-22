"""Перевірка виконавця bat-файлів. Запуск: python -m unittest discover tests"""
import os, sys, tempfile, threading, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../app/src/main/python"))
import batrun


class Bridge:
    def __init__(self, lines=()):
        self.out, self.lines, self.stop = "", list(lines), False
    def write(self, s): self.out += s
    def readLine(self): return self.lines.pop(0) if self.lines else ""
    def isCancelled(self): return self.stop
    def clear(self): self.out = ""


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = os.path.realpath(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def put(self, name, data):
        p = os.path.join(self.d, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.replace("\n", "\r\n").encode())
        return p

    def bat(self, text, args="", lines=(), code=None):
        b = Bridge(lines)
        rc = batrun.run(self.put("t.bat", "@echo off\n" + text), args, b)
        if code is not None:
            self.assertEqual(rc, code, b.out)
        return b.out

    def eq(self, text, want, **kw):
        self.assertEqual(self.bat(text, **kw), want)

    def test_demo(self):
        batrun.make_demo(self.d)
        b = Bridge()
        self.assertEqual(batrun.run(self.d + "/test.bat", "", b), 0, b.out)
        self.assertIn("Усе працює!", b.out)
        os.remove(self.d + "/original.bin")
        os.rename(self.d + "/packed.lz", self.d + "/my file (1).lz")
        b = Bridge()
        batrun.run(self.d + "/unpack.bat", self.d + "/my file (1).lz", b)
        self.assertEqual(os.path.getsize(self.d + "/my file (1).bin"), 8192, b.out)

    def test_args(self):
        self.put("gfx/A.bin", b"x")
        self.put("s.py", "import sys,os\nprint(sys.argv[1:], os.path.exists(sys.argv[1]))")
        self.eq('python s.py "GFX\\a.BIN" -o "два слова" 5', "[%r, '-o', 'два слова', '5'] True\n" % "gfx/A.bin")
        self.eq('s.py gfx\\A.bin', "['gfx/A.bin'] True\n")
        self.eq('py -3 -u s.py gfx\\A.bin', "['gfx/A.bin'] True\n")

    def test_exit_codes(self):
        self.put("s.py", "import sys\nsys.exit(int(sys.argv[1]))")
        self.eq("python s.py 3\necho %errorlevel%\nif errorlevel 3 echo big\npython s.py 0 && echo ok || echo bad\npython s.py 1 && echo ok || echo bad",
                "3\nbig\nok \nbad\n")
        self.bat("exit /b 7", code=7)

    def test_error_text(self):
        self.put("s.py", "import nosuchlib")
        o = self.bat("python s.py\necho далі")
        self.assertIn("requirements.txt", o); self.assertIn("далі", o)
        self.assertNotIn("batrun.py", o)

    def test_module_reload(self):
        self.put("s.py", "import helper\nprint(helper.X)")
        self.put("helper.py", "X = 1"); self.eq("python s.py", "1\n")
        self.put("helper.py", "X = 22"); self.eq("python s.py", "22\n")

    def test_vars(self):
        self.eq('set "a=Hello World"\necho %a:~0,5%-%a:World=Bob%-%a:~-3%-%%', "Hello-Hello Bob-rld-%\n")
        self.eq("set /a n=2+3*4, m=n%%5\nset /a n+=1\necho %n% %m%\nset /a h=0x10*2\necho %h%", "15 4\n32\n")
        self.eq("set x=1\nset x=\nif not defined x echo none", "none\n")
        self.eq("setlocal\nset q=1\nendlocal\necho [%q%]", "[]\n")

    def test_delayed(self):
        self.eq("setlocal enabledelayedexpansion\nset n=0\nfor /L %%i in (1,1,3) do (\n  set /a n+=%%i\n  echo %n% !n!\n)", "0 1\n0 3\n0 6\n")

    def test_for(self):
        for n in ("b.bin", "a.bin", "c.txt", "sub/d.bin"):
            self.put(n, b"1234")
        self.eq("for %%f in (*.bin) do echo %%f %%~nf %%~xf %%~zf", "a.bin a .bin 4\nb.bin b .bin 4\n")
        self.eq("for %%f in (one two,three) do echo %%f", "one\ntwo\nthree\n")
        self.eq("for /d %%d in (*) do echo %%d", "sub\n")
        self.eq("for /r %%f in (*.bin) do echo %%~nxf", "a.bin\nb.bin\nd.bin\n")
        self.eq('for /f "tokens=1,2* delims=, " %%a in ("x,y z w") do echo %%a-%%b-%%c', "x-y-z w\n")
        self.eq("for /f \"delims=\" %%a in ('dir /b *.bin') do echo [%%a]", "[a.bin]\n[b.bin]\n")

    def test_if(self):
        self.put("a.bin", b"")
        self.eq('if exist a.bin (echo yes) else (echo no)\nif exist z (\necho yes\n) else if 5 GTR 10 (\necho gt\n) else (\necho last\n)', "yes\nlast\n")
        self.eq('if /i "ABC"=="abc" echo same\nif not a==b echo diff\nif "%~1"=="" echo empty', "same\ndiff\nempty\n")
        self.eq('if exist z (echo a) \necho b (дужки) c', "b (дужки) c\n")

    def test_flow(self):
        self.eq("set n=0\n:loop\nset /a n+=1\nif %n% lss 3 goto loop\necho %n%\ncall :sub hi there\necho back\ngoto :eof\n:sub\necho %1 %2\nexit /b 0", "3\nhi there\nback\n")
        self.put("other.bat", "@echo off\necho other %1\nexit /b 4")
        self.eq("call other.bat z\necho %errorlevel%\nother.bat y\necho never", "other z\n4\nother y\n")

    def test_files(self):
        self.put("a.bin", b"A\x00"); self.put("b.bin", b"B")
        self.bat("copy /b a.bin+b.bin c.bin >nul\nmd out\\deep\nmove c.bin out\\deep >nul\nren b.bin z.bin\ndel a.bin", code=0)
        with open(self.d + "/out/deep/c.bin", "rb") as f: self.assertEqual(f.read(), b"A\x00B")
        self.assertEqual(sorted(os.listdir(self.d)), ["out", "t.bat", "z.bin"])
        self.eq("cd out\\deep\ncd ..\nif exist deep echo here\npushd deep\npopd\nif exist deep echo here", "here\nhere\n")
        self.eq('cd /d "%~dp0"\nif exist z.bin echo ok\nrd /s /q out\nif not exist out echo gone', "ok\ngone\n")

    def test_redirect(self):
        self.put("s.py", "import sys\nprint('out')\nprint('err', file=sys.stderr)")
        self.eq("python s.py > l.txt 2>&1\necho more>> l.txt\ntype l.txt", "out\nerr\nmore\n")
        self.eq("python s.py 2>nul", "out\n")
        self.put("r.py", "import sys\nprint(sys.stdin.read().upper(), end='')")
        self.eq("echo abc| python r.py", "ABC\n")

    def test_input(self):
        self.put("s.py", "print('hi ' + input('Name? '))")
        self.eq("python s.py\nset /p v=V? \necho [%v%]", "Name? hi Zuko\nV? [77]\n", lines=["Zuko", "77"])

    def test_misc(self):
        self.eq("echo.\necho a ^& b ^> c\necho \"x & y\"\necho one & echo two\nrem nope\n:: nope\ntitle x", "\na & b > c\n\"x & y\"\none \ntwo\n")
        self.eq("chcp 65001 >nul\necho Привіт", "Привіт\n")
        self.assertIn("програма Windows", self.bat("lzss.exe -d a b"))
        o = self.bat("echo 1\ncopy C:\\x\\a.bin b.bin"); self.assertIn("рядок 3", o); self.assertIn("диск Windows", o)
        self.put("s.py", "import os\nos.system('echo from system')\nprint(os.environ['ZZ'])")
        self.eq("set ZZ=5\npython s.py", "from system\n5\n")
        self.put("c.bat", "@echo off\r\necho Розпаковую файл".encode("cp866"))
        b = Bridge(); batrun.run(self.d + "/c.bat", "", b); self.assertEqual(b.out, "Розпаковую файл\n")
        self.put("c.bat", "@echo off\r\necho Розпаковую файл".encode("cp1251"))
        b = Bridge(); batrun.run(self.d + "/c.bat", "", b); self.assertEqual(b.out, "Розпаковую файл\n")

    def test_python_checks(self):
        for check in (
            "where python >nul 2>nul\nif errorlevel 1 (echo bad) else (echo ok)",
            "where /q py\nif %errorlevel% neq 0 (echo bad) else echo ok",
            'set "PY="\nwhere py >nul 2>&1 && set "PY=py -3"\nif not defined PY (where python >nul 2>&1 && set "PY=python")\nif not defined PY (\necho bad\n) else (\n%PY% -c "print(\'ok\')"\n)',
            "python --version >nul 2>&1\nif not %errorlevel%==0 goto bad\necho ok\ngoto :eof\n:bad\necho bad",
            "py -3 --version >nul 2>&1 || (echo bad & exit /b 1)\necho ok",
            "set P=\nfor /f \"delims=\" %%i in ('where python 2^>nul') do set P=%%i\nif \"%P%\"==\"\" (echo bad) else \"%P%\" -c \"print('ok')\"",
            "python --version 2>&1 | findstr /i \"python\" >nul\nif errorlevel 1 (echo bad) else echo ok",
            "python -m pip --version >nul\nif errorlevel 1 (echo bad) else echo ok",
        ):
            with self.subTest(check):
                self.assertEqual(self.bat(check), "ok\n")
        self.eq("where nosuch 2>nul || echo none", "none\n")
        self.assertIn("nosuchlib", self.bat("pip3 install nosuchlib==1.0\nif errorlevel 1 echo e"))
        self.put("json_req.txt", "json>=1 # x\n")
        self.bat("python -m pip install --quiet -r json_req.txt", code=0)

    def test_buffer(self):
        self.put("s.py", "import sys\nsys.stdout.buffer.write(b'raw')\nsys.stdout.reconfigure(encoding='utf-8')")
        self.eq("python s.py", "raw")

    def test_cancel(self):
        self.put("s.py", "x = 0\nwhile True: x += 1")
        b = Bridge(); res = []
        t = threading.Thread(target=lambda: res.append(batrun.run(self.put("t.bat", "@python s.py\n@echo never"), "", b)))
        t.start(); time.sleep(.5); b.stop = True; batrun.cancel(); t.join(5)
        self.assertFalse(t.is_alive()); self.assertEqual((res, b.out), ([-1], ""))


if __name__ == "__main__":
    unittest.main()
