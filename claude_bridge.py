"""
Tiketto: Claude на этом компьютере вместо API-ключа.

Программа принимает запросы сайта Tiketto и передаёт их команде `claude` (Claude Code),
в которой ты вошёл в свой аккаунт Claude Pro или Max. Ключ API не нужен.

Запуск: 4_connect_claude.bat или  python claude_bridge.py
Нужно:  Python 3.10+, установленный Claude Code и вход в аккаунт (команда claude).

Что здесь важно для безопасности:
  * слушает только 127.0.0.1, из сети и интернета сюда не попасть;
  * отвечает только сайтам из списка ALLOWED и только с кодом подключения;
  * у Claude отключены все инструменты: он не читает файлы и ничего не запускает, только пишет текст;
  * это личное подключение. Отвечать через свою подписку другим людям нельзя, для этого есть ключ API.
"""
import hmac, json, os, re, secrets, shutil, subprocess, sys, tempfile, threading, time, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST, PORT = "127.0.0.1", 8765                 # порт записан и в приложении (BRIDGE.port), менять вместе
SITE = "https://rgfffy63-sudo.github.io/biletkart/"
ALLOWED = {"https://rgfffy63-sudo.github.io", "https://tiketto.example", "http://localhost:8000", "http://127.0.0.1:8000"}   # tiketto.example: приложение для Windows
ALLOWED |= {o.strip().rstrip("/") for o in os.environ.get("BRIDGE_ORIGINS", "").split(",") if o.strip()}
MODEL = os.environ.get("BRIDGE_MODEL", "haiku")   # haiku: самая быстрая модель, меньше всего расходует лимиты подписки
DAILY = int(os.environ.get("BRIDGE_DAILY", "200") or 200)
TIMEOUT = 170
MAX_BODY, MAX_PROMPT = 24 * 1024 * 1024, 300_000
SYSTEM = ("Ты помогаешь студенту готовиться к экзамену в приложении Tiketto. Выполняй задание из сообщения и "
          "строго соблюдай формат ответа, который в нём описан. Не добавляй вступлений и пояснений от себя.")
CODE_FILE = Path(os.environ.get("BRIDGE_CODE_FILE", str(Path(__file__).resolve().with_name("pair_code.txt"))))
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class BridgeError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message); self.status, self.code, self.message = status, code, message


def pair_code():
    """Код подключения: сайт присылает его с каждым запросом. Лежит в pair_code.txt, удали файл, и код сменится."""
    try:
        c = CODE_FILE.read_text(encoding="utf-8").strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{12,64}", c):
            return c
    except OSError:
        pass
    c = secrets.token_urlsafe(12)
    try:
        CODE_FILE.write_text(c + "\n", encoding="utf-8")
    except OSError:
        pass
    return c


CODE = pair_code()


def find_claude():
    own = os.environ.get("CLAUDE_CLI")
    if own:
        return own if Path(own).is_file() else None
    home, app = Path.home(), os.environ.get("APPDATA", "")
    places = [shutil.which("claude"), home / ".local/bin/claude.exe", home / ".local/bin/claude", Path(app) / "npm/claude.cmd" if app else None]
    return next((str(p) for p in places if p and Path(p).is_file()), None)


def clean_env():
    """Убираем ключи API: иначе Claude Code списывал бы деньги с ключа, а не работал по подписке."""
    return {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}


def run(args, data="", timeout=30):
    cli = find_claude()
    if not cli:
        raise BridgeError(503, "claude_missing", "Claude Code не установлен. Выполни первый шаг из настроек")
    with tempfile.TemporaryDirectory(prefix="biletkart-", ignore_cleanup_errors=True) as cwd:  # пустая папка: Claude не видит ничьих файлов
        try:
            return subprocess.run([cli, *args], input=data, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, cwd=cwd, env=clean_env(), creationflags=CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise BridgeError(504, "claude_error", "Claude слишком долго отвечает. Попробуй ещё раз")
        except OSError as e:
            raise BridgeError(502, "claude_error", f"Не получилось запустить Claude Code: {e}")


_login = {"at": 0.0, "ok": False, "msg": ""}


def check_login(fresh=False):
    if not fresh and time.time() - _login["at"] < (60 if _login["ok"] else 4):
        return _login["ok"], _login["msg"]
    ok, msg = False, "В Claude Code не выполнен вход. Набери в PowerShell команду claude и войди в аккаунт"
    try:
        r = run(["auth", "status", "--json"])
        try:
            ok = bool(json.loads(r.stdout).get("loggedIn"))
        except (ValueError, AttributeError):
            ok = r.returncode == 0
        if ok:
            msg = ""
    except BridgeError as e:
        msg = e.message
    _login.update(at=time.time(), ok=ok, msg=msg)
    return ok, msg


_use = {"day": "", "n": 0}
_one = threading.Lock()   # подписка личная, поэтому запросы идут по одному


def used_today():
    day = time.strftime("%Y-%m-%d")
    if _use["day"] != day:
        _use.update(day=day, n=0)
    return _use["n"]


def explain(text):
    """Переводим ответ Claude Code об ошибке в понятную причину."""
    t = (text or "").strip()
    if re.search(r"not logged in|/login|invalid api key|authentication|oauth|unauthorized", t, re.I):
        _login["at"] = 0
        return BridgeError(401, "claude_login", "Нужно заново войти в Claude: набери в PowerShell команду claude")
    if re.search(r"limit|quota|overloaded|429|529", t, re.I):
        return BridgeError(429, "claude_limit", "Лимит подписки Claude пока исчерпан. " + t[:160])
    return BridgeError(502, "claude_error", "Claude не ответил: " + (t[:200] or "причина неизвестна"))


def ask(prompt, images):
    args = ["-p", "--model", MODEL, "--tools", "", "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
            "--no-session-persistence", "--system-prompt", SYSTEM]
    if images:   # картинки передаются только потоковым форматом
        content = []
        for u in images:
            m = re.fullmatch(r"data:(image/(?:png|jpeg|webp|gif));base64,([A-Za-z0-9+/=]+)", u)
            if not m:
                raise BridgeError(400, "bad_image", "Неверный формат изображения")
            content.append({"type": "image", "source": {"type": "base64", "media_type": m[1], "data": m[2]}})
        content.append({"type": "text", "text": prompt})
        data = json.dumps({"type": "user", "message": {"role": "user", "content": content}}, ensure_ascii=False) + "\n"
        args += ["--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
    else:
        data = prompt
        args += ["--output-format", "json"]
    r = run(args, data, TIMEOUT)
    res = None
    for line in reversed(r.stdout.strip().splitlines()):   # в обоих форматах итог лежит в последнем объекте type=result
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if isinstance(j, dict) and j.get("type") == "result":
            res = j; break
    if res is None:
        raise explain(r.stderr or r.stdout)
    text = str(res.get("result") or "").strip()
    if res.get("is_error") or r.returncode != 0:
        raise explain(text or r.stderr)
    if not text:
        raise BridgeError(502, "claude_error", "Claude вернул пустой ответ. Попробуй ещё раз")
    return text


class Handler(BaseHTTPRequestHandler):
    server_version = "TikettoBridge"
    timeout = 60

    def log_message(self, *a):
        pass

    def origin(self):
        o = (self.headers.get("Origin") or "").rstrip("/")
        return o if o in ALLOWED else ""

    def send(self, status, obj=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8") if obj is not None else b""
        self.send_response(status)
        if self.origin():
            self.send_header("Access-Control-Allow-Origin", self.origin())
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-BK-Code")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Vary", "Origin")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def guard(self):
        # чужой сайт мог бы направить своё имя на 127.0.0.1, поэтому смотрим и на Host, и на Origin, и на код
        if (self.headers.get("Host") or "").lower() not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            raise BridgeError(403, "bridge_host", "Неверный адрес")
        if not self.origin():
            raise BridgeError(403, "bridge_origin", "Этому сайту подключаться нельзя")

    def check_code(self):
        if not hmac.compare_digest((self.headers.get("X-BK-Code") or "").encode(), CODE.encode()):
            time.sleep(0.5)
            raise BridgeError(403, "bridge_code", "Код не подошёл. Скопируй его из окна программы")

    def do_OPTIONS(self):
        try:
            self.guard(); self.send(204)
        except BridgeError as e:
            self.send(e.status, {"error": e.code, "message": e.message})

    def do_GET(self): self.handle_api("GET")
    def do_POST(self): self.handle_api("POST")

    def handle_api(self, method):
        try:
            self.guard(); self.check_code()
            if (method, self.path) == ("GET", "/status"):
                ok, msg = check_login()
                return self.send(200, {"ready": ok, "message": msg, "vision": True, "model": MODEL, "model_title": "Claude " + MODEL.capitalize() if MODEL.isalpha() else MODEL,
                                       "limit": DAILY, "left": max(0, DAILY - used_today())})
            if (method, self.path) == ("POST", "/ai"):
                return self.send(200, self.answer())
            raise BridgeError(404, "not_found", "Нет такого адреса")
        except BridgeError as e:
            self.send(e.status, {"error": e.code, "message": e.message})
        except (ConnectionError, TimeoutError):
            pass
        except Exception as e:
            print(f"  Ошибка: {type(e).__name__}: {e}")
            self.send(500, {"error": "claude_error", "message": "Ошибка в программе подключения"})

    def answer(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise BridgeError(413, "too_large", "Слишком большой запрос")
        try:
            b = json.loads(self.rfile.read(n).decode("utf-8"))
            prompt, images = str(b.get("prompt") or ""), [str(x) for x in (b.get("images") or [])][:4]
        except (ValueError, AttributeError):
            raise BridgeError(400, "bad_json", "Неверный запрос")
        if not prompt.strip():
            raise BridgeError(400, "empty_prompt", "Пустой запрос")
        if len(prompt) > MAX_PROMPT:
            raise BridgeError(413, "too_large", "Слишком длинный запрос")
        if not _one.acquire(timeout=TIMEOUT):
            raise BridgeError(429, "claude_limit", "Claude занят предыдущим запросом")
        try:
            if used_today() >= DAILY:
                raise BridgeError(429, "claude_limit", f"Дневной потолок, {DAILY} запросов, достигнут. Его можно поднять переменной BRIDGE_DAILY")
            t0 = time.time(); text = ask(prompt, images); _use["n"] += 1
            print(f"  {time.strftime('%H:%M')}  ответ за {time.time() - t0:.0f} с, сегодня запросов: {_use['n']}")
            return {"text": text, "left": max(0, DAILY - _use["n"]), "limit": DAILY}
        finally:
            _one.release()


class Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"   # в Windows этот флаг разрешил бы второй программе занять тот же порт
    daemon_threads = True


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except AttributeError:
        pass
    print("\n  Tiketto: подключение Claude\n")
    if not find_claude():
        print("  Claude Code не найден. Открой PowerShell и вставь команду:\n\n      irm https://claude.ai/install.ps1 | iex\n\n  Потом набери claude, войди в аккаунт и запусти этот файл ещё раз.\n")
        return 1
    ok, msg = check_login(True)
    if not ok:
        print("  " + msg + ".\n  Когда войдёшь, запусти этот файл ещё раз.\n")
        return 1
    try:
        srv = Server((HOST, PORT), Handler)
    except OSError:
        print("  Программа уже запущена в другом окне. Закрой его или пользуйся им.\n")
        return 1
    site = next((a for a in sys.argv[1:] if a.startswith("http")), SITE)
    print(f"  Готово. Модель: {MODEL}, не больше {DAILY} запросов в день.")
    print(f"  Код для сайта: {CODE}")
    print("  Код никому не показывай. Чтобы отключить Claude, закрой это окно.\n")
    if "--no-open" not in sys.argv:
        webbrowser.open(site + "#claude=" + CODE)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
