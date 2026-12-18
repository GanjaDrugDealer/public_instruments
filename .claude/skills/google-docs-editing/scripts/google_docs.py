"""Use a shared Google Doc through Google's MCP server from any project agent."""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request

from docs_auth import access_token, login, opener


ENDPOINT = "https://docsmcp.googleapis.com/mcp/v1"
VERSION = "2026-07-28"
CLIENT = {"name": "google-docs-editing", "version": "1"}
CAPABILITIES = {"elicitation": {"form": {}}}


def ask_google_approval(request):
    """Only the human at the workstation can submit a Google approval."""
    import tkinter as tk
    from tkinter.scrolledtext import ScrolledText

    params = request.get("params", {})
    field = params.get("requestedSchema", {}).get("properties", {}).get("approval_choice", {})
    options = field.get("enum", [])
    labels = field.get("enumNames", [])
    if request.get("method") != "elicitation/create" or params.get("mode") != "form" or not options:
        raise ValueError("Google запросил неподдерживаемую форму подтверждения.")
    root = tk.Tk()
    root.title("Google Docs — решение пользователя")
    preview = ScrolledText(root, width=80, height=18, wrap="word")
    preview.insert("1.0", params.get("message", "") + "\n\n" + field.get("title", ""))
    preview.configure(state="disabled")
    preview.pack(fill="both", expand=True)
    decision = {"action": "cancel"}

    def choose(value):
        decision.update(action="accept", content={"approval_choice": value})
        root.destroy()

    for i, value in enumerate(options):
        label = labels[i] if i < len(labels) else value
        tk.Button(root, text=label, command=lambda v=value: choose(v)).pack(fill="x")
    root.after(300_000, root.destroy)
    root.mainloop()
    return decision


def document_id(value):
    match = re.fullmatch(r"https://docs\.google\.com/document/(?:u/\d+/)?d/([\w-]+)(?:[/#?].*)?", value)
    if match:
        return match[1]
    if re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return value
    raise ValueError("Нужна ссылка на Google Документ или его ID.")


def google_error(exc, text=None):
    """Текст причины из тела ошибки Google (без заголовков и ключей)."""
    try:
        if text is None:
            text = exc.read().decode("utf-8", "replace")
        body = json.loads(text or "{}")
        if not isinstance(body, dict):
            body = {}
    except (ValueError, OSError):
        body = {}
    error = body.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error.get("status") or exc.reason)
    if error == "invalid_grant":
        return "вход устарел или отозван (invalid_grant). Повторите login"
    if error:
        return f"{error}: {body.get('error_description', '')}".rstrip(": ")
    return str(exc.reason)


def looks_mangled(text):
    """Кириллица, переданная через stdin в PowerShell 5.1 с ASCII-кодировкой, превращается в '?'."""
    if any(ord(ch) > 127 for ch in text):
        return False
    return any(re.fullmatch(r"\?{2,}[.,:;!»)]*", word) for word in text.split())


def input_text(args):
    """Текст команды из --text-file (UTF-8) или stdin; отказ при испорченной кодировке stdin."""
    if getattr(args, "text_file", None):
        return Path(args.text_file).read_text(encoding="utf-8-sig")
    text = sys.stdin.read().lstrip("\ufeff")
    if looks_mangled(text):
        raise ValueError("Текст из stdin пришёл со знаками «?» вместо букв (кодировка консоли). "
                         "Сохраните его в файл UTF-8 и передайте через --text-file ПУТЬ.")
    return text


def get_result(message):
    if "error" in message:
        raise ValueError("MCP: " + str(message["error"].get("message", "ошибка запроса")))
    result = message["result"]
    if result.get("isError"):
        raise ValueError("Ошибка Google: " + str(result.get("content", [])))
    return result


class Docs:
    def __init__(self, token):
        self.headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
                        "MCP-Protocol-Version": VERSION,
                        "Accept": "application/json, text/event-stream"}
        self.counter = 0

    def call(self, method, params):
        self.counter += 1
        if method.startswith("tools/"):
            params = dict(params, _meta={"io.modelcontextprotocol/protocolVersion": VERSION,
                                         "io.modelcontextprotocol/clientInfo": CLIENT,
                                         "io.modelcontextprotocol/clientCapabilities": CAPABILITIES})
        message = {"jsonrpc": "2.0", "method": method, "params": params, "id": self.counter}
        headers = {**self.headers, "Mcp-Method": method}
        if method == "tools/call":
            headers["Mcp-Name"] = params["name"]
        req = Request(ENDPOINT, json.dumps(message).encode(), headers)
        with opener.open(req, timeout=60) as response:
            if response.headers.get_content_type() == "text/event-stream":
                lines = []
                for raw in response:
                    line = raw.decode().rstrip("\r\n")
                    if line.startswith("data:"):
                        lines.append(line[5:].lstrip())
                    elif not line and lines:
                        event = json.loads("\n".join(lines))
                        lines.clear()
                        if event.get("id") == self.counter and "method" not in event:
                            return get_result(event)
                        if "method" in event and "id" in event:
                            raise ValueError("Сервер запросил интерактивное подтверждение: " + event["method"])
                raise ValueError("Поток MCP завершился без результата. Перечитайте документ перед повтором.")
            return get_result(json.load(response))

    def tool(self, suffix, args):
        available = []
        page = {}
        while True:
            result = self.call("tools/list", page)
            available.extend(t["name"] for t in result["tools"])
            if not result.get("nextCursor"):
                break
            page = {"cursor": result["nextCursor"]}
        names = [name for name in available if name.split(".")[-1] == suffix]
        if len(names) != 1:
            raise ValueError(f"{suffix} отсутствует в списке Google: {available}")
        call = {"name": names[0], "arguments": args}
        result = self.call("tools/call", call)
        while result.get("resultType") == "input_required":
            forms = result.get("inputRequests", {})
            if not forms or not result.get("requestState"):
                raise ValueError("Google вернул неполную форму подтверждения.")
            answers = {key: ask_google_approval(req) for key, req in forms.items()}
            call.update(requestState=result["requestState"],
                        inputResponses={**call.get("inputResponses", {}), **answers})
            result = self.call("tools/call", call)
        return result


def update_args(args):
    control = {"requiredRevisionId": args.revision}
    if args.command == "suggest":
        try:
            requests = json.loads(input_text(args))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Правки должны быть JSON-массивом: {exc}") from exc
        if not isinstance(requests, list) or not requests:
            raise ValueError("Передайте JSON-массив правок через stdin или --text-file.")
        permitted = {"insertText", "deleteContentRange", "updateTextStyle", "updateParagraphStyle"}
        if any(not isinstance(r, dict) or len(r) != 1 or not set(r) <= permitted for r in requests):
            raise ValueError("Поддерживаются предложения текста и форматирования.")
        control["writeMode"] = "SUGGEST"
    else:
        content = input_text(args).strip()
        if not content:
            raise ValueError("Передайте текст через stdin или --text-file.")
        if args.command == "comment":
            if args.start < 1 or args.end <= args.start:
                raise ValueError("Нужен непустой диапазон Google Docs в единицах UTF-16.")
            span = {"tabId": args.tab, "startIndex": args.start, "endIndex": args.end}
            requests = [{"insertComment": {"content": content, "range": span}}]
        else:
            key = "suggestionId" if args.suggestion else "commentId"
            requests = [{"addCommentReply": {key: args.thread, "post": {"content": content}}}]
    return {"documentId": document_id(args.document), "requests": requests, "writeControl": control}


def read_document(token, params):
    result = Docs(token).tool("read_doc", params)
    if result.get("structuredContent", {}).get("content", {}).get("commentsViewMode") == "COMMENTS_VIEW_MODE_INCLUDED":
        return result
    doc = rest_document(token, params["documentId"])
    content = {"content": doc}
    return {"structuredContent": content, "content": [{"type": "text", "text": json.dumps(content, ensure_ascii=False)}]}


def rest_document(token, doc_id):
    """Документ с ветками через Docs API."""
    url = (f"https://docs.googleapis.com/v1/documents/{doc_id}?includeTabsContent=true"
           "&suggestionsViewMode=SUGGESTIONS_INLINE&commentsViewMode=COMMENTS_VIEW_MODE_INCLUDED")
    with opener.open(Request(url, headers={"Authorization": "Bearer " + token}), timeout=60) as response:
        doc = json.load(response)
    if doc.get("commentsViewMode") != "COMMENTS_VIEW_MODE_INCLUDED":
        raise ValueError("Google не подтвердил чтение веток комментариев.")
    return doc


def threads(node):
    """Все ветки комментариев и предложений (словари с headPost) в любом месте ответа."""
    if isinstance(node, dict):
        if "headPost" in node:
            yield node
        for value in node.values():
            yield from threads(value)
    elif isinstance(node, list):
        for value in node:
            yield from threads(value)


def own_posts(doc, text, request):
    """Записи текущего аккаунта с тем же текстом там, куда пишет запрос."""
    text = text.strip()
    if "addCommentReply" in request:
        target = request["addCommentReply"]
        key = "suggestionId" if "suggestionId" in target else "commentId"
        found = [t for t in threads(doc) if t.get(key) == target[key]]
        if not found:
            raise ValueError(f"Ветка {target[key]} не найдена при чтении. Проверьте ID и флаг --suggestion.")
        posts = [p for t in found for p in t.get("replies", [])]
    else:
        posts = [t["headPost"] for t in threads(doc) if "commentId" in t]
    return [p for p in posts if not p.get("deleted") and p.get("author", {}).get("me")
            and str(p.get("content", "")).strip() == text]


def write_once(token, params, allow_duplicate=False):
    """Комментарий или ответ без повтора: проверка до записи и автор после неё."""
    request = params["requests"][0]
    body = request.get("insertComment") or request["addCommentReply"]["post"]
    text = body["content"]
    doc_id = params["documentId"]
    if not allow_duplicate:
        same = own_posts(rest_document(token, doc_id), text, request)
        if same:
            raise ValueError("Такой текст от вашего аккаунта уже есть (postId "
                             f"{same[0].get('postId', '?')}). Повторная запись не выполнена; "
                             "для намеренного повтора добавьте --allow-duplicate.")
    result = write_document(token, params)
    try:
        posts = own_posts(rest_document(token, doc_id), text, request)
    except (ValueError, HTTPError, URLError, OSError) as exc:
        posts = []
        print(f"Запись сохранена, но перечитать документ не удалось: {exc}", file=sys.stderr)
    if posts:
        post = posts[-1]
        result["verified"] = {"postId": post.get("postId"), "author": post.get("author", {})}
    else:
        result["verified"] = None
        print("Запись сохранена, но при перечитывании не найдена. Не повторяйте, проверьте документ.",
              file=sys.stderr)
    return result


def write_document(token, params):
    url = f"https://docs.googleapis.com/v1/documents/{params['documentId']}:batchUpdate"
    payload = {key: params[key] for key in ("requests", "writeControl")}
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    with opener.open(Request(url, json.dumps(payload).encode(), headers), timeout=60) as response:
        result = json.load(response)
    if result.get("commentUpdateState") != "ALL_SAVED":
        raise ValueError("Google не подтвердил сохранение всех веток. Перечитайте документ перед повтором.")
    if params["writeControl"].get("writeMode") == "SUGGEST" and not any(
        entry.get("createdSuggestionIds") for entry in result.get("suggestionResponses", [])
    ):
        raise ValueError("Google не вернул ID созданного предложения. Перечитайте документ.")
    return result


def existing_copies(token, title):
    """Документы владельца входа с таким же именем в корне «Моего диска»."""
    name = title.replace("\\", "\\\\").replace("'", "\\'")
    query = (f"name = '{name}' and 'root' in parents and trashed = false and 'me' in owners "
             "and mimeType = 'application/vnd.google-apps.document'")
    url = "https://www.googleapis.com/drive/v3/files?" + urlencode({"q": query, "fields": "files(id,name)"})
    with opener.open(Request(url, headers={"Authorization": "Bearer " + token}), timeout=60) as response:
        return json.load(response).get("files", [])


def copy_document(token, source, title, allow_duplicate=False):
    """Создаёт закрытую копию в корне «Моего диска» и возвращает её свойства."""
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    base = "https://www.googleapis.com/drive/v3/files/"
    fields = "id,name,webViewLink,owners(emailAddress),permissions(type,role,emailAddress)"
    body = json.dumps({"name": title, "parents": ["root"]}).encode()
    req = Request(f"{base}{document_id(source)}/copy?supportsAllDrives=true&fields=id", body, headers)
    try:
        found = [] if allow_duplicate else existing_copies(token, title)
        if found:
            links = ", ".join(f"https://docs.google.com/document/d/{f['id']}/edit" for f in found)
            raise ValueError(f"В корне Диска уже есть документ «{title}»: {links}. Проверьте, не создан ли он "
                             "прошлым запуском; для ещё одной копии добавьте --allow-duplicate.")
        with opener.open(req, timeout=120) as response:
            new_id = json.load(response)["id"]
    except HTTPError as exc:
        if exc.code != 403:
            raise
        detail = exc.read().decode("utf-8", "replace")
        if "accessNotConfigured" in detail or "SERVICE_DISABLED" in detail:
            raise ValueError("В проекте Google Cloud выключен Drive API. Владелец проекта включает его "
                             "в консоли (APIs & Services → Google Drive API → Enable).") from exc
        if "insufficient" in detail.lower():
            raise ValueError("Вход без доступа к Drive. Повторите login и разрешите работу с файлами.") from exc
        reason = google_error(exc, detail)
        raise ValueError(f"Google Drive отказал в копировании ({reason}). Проверьте доступ к исходному файлу.") from exc
    meta = Request(f"{base}{new_id}?supportsAllDrives=true&fields={fields}", headers=headers)
    with opener.open(meta, timeout=60) as response:
        info = json.load(response)
    shared = [p for p in info.get("permissions", []) if p.get("type") in ("anyone", "domain")]
    if shared:
        raise ValueError(f"Копия {new_id} открыта шире владельца: {shared}. Проверьте доступ вручную.")
    info["url"] = f"https://docs.google.com/document/d/{new_id}/edit"
    return info


def share_document(token, document, email, role):
    """Даёт одному человеку доступ к документу без письма от Google и возвращает итоговые права."""
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    base = f"https://www.googleapis.com/drive/v3/files/{document_id(document)}"
    fields = "name,permissions(type,role,emailAddress,displayName)"

    def current():
        with opener.open(Request(f"{base}?supportsAllDrives=true&fields={fields}", headers=headers), timeout=60) as r:
            return json.load(r)

    info = current()
    same = [p for p in info.get("permissions", []) if (p.get("emailAddress") or "").lower() == email.lower()]
    if same:
        info["note"] = f"Доступ уже есть: {same[0].get('role')}. Запись не выполнена."
    else:
        query = urlencode({"sendNotificationEmail": "false", "supportsAllDrives": "true", "fields": "id"})
        body = json.dumps({"type": "user", "role": role, "emailAddress": email}).encode()
        try:
            with opener.open(Request(f"{base}/permissions?{query}", body, headers), timeout=60) as response:
                json.load(response)
        except HTTPError as exc:
            raise ValueError(f"Google Drive не выдал доступ ({google_error(exc)}). "
                             "Менять права может владелец или редактор файла.") from exc
        info = current()
    if not any((p.get("emailAddress") or "").lower() == email.lower() for p in info.get("permissions", [])):
        raise ValueError("Доступ не появился в правах файла. Проверьте документ вручную.")
    info["open"] = [p for p in info.get("permissions", []) if p.get("type") in ("anyone", "domain")]
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    subs.add_parser("login").add_argument("client_json")
    copy = subs.add_parser("copy")
    copy.add_argument("document")
    copy.add_argument("--title", required=True)
    copy.add_argument("--allow-duplicate", action="store_true", help="создать копию, даже если такое имя есть")
    share = subs.add_parser("share")
    share.add_argument("document")
    share.add_argument("--email", required=True)
    share.add_argument("--role", choices=["reader", "commenter", "writer"], default="commenter")
    for name in ("read", "suggest", "comment", "reply"):
        sub = subs.add_parser(name)
        sub.add_argument("document")
        if name != "read":
            sub.add_argument("--revision", required=True)
            sub.add_argument("--text-file", help="текст или JSON правок в UTF-8 вместо stdin")
        if name in ("comment", "reply"):
            sub.add_argument("--allow-duplicate", action="store_true",
                             help="записать, даже если такой же текст от вас уже есть")
        if name == "comment":
            sub.add_argument("--tab", required=True)
            sub.add_argument("--start", type=int, required=True)
            sub.add_argument("--end", type=int, required=True)
        if name == "reply":
            sub.add_argument("--thread", required=True)
            sub.add_argument("--suggestion", action="store_true")
    args = parser.parse_args()
    if args.command == "login":
        login(args.client_json)
        return
    if args.command == "copy":
        result = copy_document(access_token(), args.document, args.title, args.allow_duplicate)
        print(json.dumps(result, ensure_ascii=False))
        return
    if args.command == "share":
        print(json.dumps(share_document(access_token(), args.document, args.email, args.role), ensure_ascii=False))
        return
    reading = args.command == "read"
    params = {"documentId": document_id(args.document), "commentsIncluded": True} if reading else update_args(args)
    token = access_token()
    if reading:
        result = read_document(token, params)
    elif args.command == "suggest":
        result = write_document(token, params)
    else:
        result = write_once(token, params, args.allow_duplicate)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except HTTPError as exc:
        sys.exit(f"Google HTTP {exc.code}: {google_error(exc)}. При ошибке записи проверьте документ перед повтором.")
    except KeyError as exc:
        sys.exit(f"В ответе Google нет ожидаемого поля {exc}. Перечитайте документ перед повтором.")
    except (ValueError, OSError, URLError) as exc:
        sys.exit(str(exc))
