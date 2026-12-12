"""HTTP handler, routing, Host and Origin checks, and server setup."""

import json
import queue
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs, unquote, urlsplit

from kanbot import __version__
from kanbot.activity import activity, record_heartbeat
from kanbot.agents import delete_agent, list_agents, record_event
from kanbot.api_docs import API_DOCS
from kanbot.checkins import Checkins, checkins_request
from kanbot.db import Database
from kanbot.debug import list_tables, rebuild_index, runtime, search_debug, search_index, table_rows
from kanbot.errors import ApiError
from kanbot.events import Changes
from kanbot.inbox import answer, inbox
from kanbot.jobs import ensure_jobs, list_jobs, record_job_run, update_job
from kanbot.projects import delete_project, get_project, list_projects, save_project
from kanbot.reviews import (
    decide,
    get_review,
    list_reviews,
    queue_review,
    review_diff,
    update_review,
)
from kanbot.runs import get_run, list_runs, run_log, run_transcript, start_run, update_run
from kanbot.stats import ticket_stats
from kanbot.tickets import (
    add_note,
    claim_ticket,
    create_ticket,
    delete_ticket,
    get_ticket,
    list_tickets,
    update_ticket,
)
from kanbot.wiki import list_wiki, read_page, search_wiki, template, ticket_for_claude_md

LOCAL_HOSTS = {"127.0.0.1", "localhost"}
MAX_BODY = 1024 * 1024
TICKET_PATH = re.compile(r"^/api/tickets/(\d{1,18})$")
CLAIM_PATH = re.compile(r"^/api/tickets/(\d{1,18})/claim$")
ANSWER_PATH = re.compile(r"^/api/tickets/(\d{1,18})/answer$")
NOTES_PATH = re.compile(r"^/api/tickets/(\d{1,18})/notes$")
AGENT_PATH = re.compile(r"^/api/agents/([\w.:-]{1,200})$")
PROJECT_PATH = re.compile(r"^/api/projects/([^/]{1,200})$")
RUN_TICKET_PATH = re.compile(r"^/api/tickets/(\d{1,18})/run$")
RUN_PATH = re.compile(r"^/api/runs/(\d{1,18})$")
RUN_LOG_PATH = re.compile(r"^/api/runs/(\d{1,18})/log$")
RUN_TRANSCRIPT_PATH = re.compile(r"^/api/runs/(\d{1,18})/transcript$")
RUN_REVIEW_PATH = re.compile(r"^/api/runs/(\d{1,18})/review$")
REVIEW_PATH = re.compile(r"^/api/reviews/(\d{1,18})$")
REVIEW_DIFF_PATH = re.compile(r"^/api/reviews/(\d{1,18})/diff$")
REVIEW_DECIDE_PATH = re.compile(r"^/api/reviews/(\d{1,18})/decision$")
DEBUG_TABLE_PATH = re.compile(r"^/api/debug/tables/([^/]{1,200})$")
JOB_PATH = re.compile(r"^/api/jobs/([a-z_]{1,50})$")
JOB_RUNS_PATH = re.compile(r"^/api/jobs/([a-z_]{1,50})/runs$")
WIKI_PAGE_PATH = re.compile(r"^/api/wiki/([^/]{1,200})/page$")
WIKI_TICKET_PATH = re.compile(r"^/api/wiki/([^/]{1,200})/claude-md-ticket$")
STATIC_PREFIX = "/static/"
# A comment line on idle event streams, so dead connections are noticed and closed.
HEARTBEAT_SECONDS = 15
STATIC_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".html": "text/html; charset=utf-8",
    ".png": "image/png",
    ".woff2": "font/woff2",
    ".json": "application/json",
}
STATIC_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")


def read_static(url_path):
    """Return (bytes, content type) for a file under the package's static/ folder, or None.

    Only plain relative paths of allowed file types qualify: no empty or dot segments, no
    encoded separators, backslashes or NUL, however the request spells them.
    """
    name = unquote(url_path.removeprefix(STATIC_PREFIX))
    # One level of decoding only; a leftover % means a double-encoded path.
    if "%" in name or "\\" in name:
        return None
    segments = name.split("/")
    if not all(STATIC_SEGMENT.fullmatch(segment) for segment in segments):
        return None
    content_type = STATIC_TYPES.get("." + segments[-1].rsplit(".", 1)[-1].lower())
    if content_type is None:
        return None
    node = resources.files("kanbot").joinpath("static", *segments)
    if not node.is_file():
        return None
    return node.read_bytes(), content_type


class Handler(BaseHTTPRequestHandler):
    server_version = "kanbot"

    def log_request(self, code="-", size="-"):
        pass

    def send_json(self, status, payload):
        self.send_bytes(status, json.dumps(payload).encode(), "application/json")

    def send_bytes(self, status, data, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def check_request_source(self):
        """Stop other websites in the user's browser from reaching this server.

        The Host check defeats DNS rebinding; the Origin check defeats cross-site
        writes. Neither affects curl or other non-browser clients.
        """
        host = self.headers.get("Host", "")
        try:
            hostname = urlsplit(f"//{host}").hostname
            origin = self.headers.get("Origin")
            origin_host = urlsplit(origin).netloc if origin else host
        except ValueError:
            raise ApiError(403, "Invalid Host or Origin header.") from None
        if hostname not in LOCAL_HOSTS or origin_host != host:
            raise ApiError(
                403, f"Request refused: Kanbot only answers on localhost, not {hostname}."
            )

    def read_body(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            raise ApiError(400, "Invalid Content-Length.") from None
        if length < 0:
            raise ApiError(400, "Invalid Content-Length.")
        if length > MAX_BODY:
            raise ApiError(413, "Request body too large.")
        try:
            body = json.loads(self.rfile.read(length))
            # JSON can carry lone surrogates, which SQLite can't store.
            json.dumps(body, ensure_ascii=False).encode()
            return body
        except ValueError:
            raise ApiError(400, "Request body must be valid JSON.") from None

    def route(self):
        self.check_request_source()
        url = urlsplit(self.path)
        path = url.path.rstrip("/") or "/"
        db = self.server.db
        method = self.command
        match = TICKET_PATH.match(path)
        claim = CLAIM_PATH.match(path)
        notes = NOTES_PATH.match(path)

        if method == "GET" and path == "/":
            html = (resources.files("kanbot") / "static" / "index.html").read_bytes()
            return self.send_bytes(200, html, "text/html; charset=utf-8")
        if method == "GET" and url.path.startswith(STATIC_PREFIX):
            found = read_static(url.path)
            if found is None:
                raise ApiError(404, f"No static file at {url.path}.")
            return self.send_bytes(200, *found)
        if method == "GET" and path == "/api":
            return self.send_json(200, {"version": __version__, **API_DOCS})
        if method == "GET" and path == "/api/events":
            return self.stream_events()
        if method != "GET":
            # What a successful write here changes; announced once the reply has gone.
            if path.startswith("/api/agent"):
                self.changed = "agents"
            elif path.startswith("/api/jobs"):
                self.changed = "activity"
            else:
                self.changed = "tickets"
        if path.startswith("/api/debug"):
            return self.debug(db, method, path, url.query)
        if path == "/api/runner/heartbeat" and method == "POST":
            # Every few seconds, and only the Activity tab cares, which polls for it.
            self.changed = None
            return self.send_json(200, record_heartbeat(db, self.read_body()))
        if path == "/api/inbox" and method == "GET":
            return self.send_json(200, inbox(db))
        if (answered := ANSWER_PATH.match(path)) and method == "POST":
            return self.send_json(200, answer(db, int(answered[1]), self.read_body()))
        if path == "/api/activity" and method == "GET":
            return self.send_json(200, activity(db))
        if path == "/api/jobs" and method == "GET":
            return self.send_json(200, list_jobs(db))
        if (job := JOB_PATH.match(path)) and method == "PATCH":
            return self.send_json(200, update_job(db, job[1], self.read_body()))
        if (job := JOB_RUNS_PATH.match(path)) and method == "POST":
            return self.send_json(201, record_job_run(db, job[1], self.read_body()))
        if path == "/api/checkins" and method == "POST":
            result = checkins_request(db, self.read_body())
            if not result["asked"]:
                self.changed = None
            return self.send_json(200, result)
        if path == "/api/tickets":
            if method == "GET":
                return self.send_json(200, list_tickets(db, url.query))
            if method == "POST":
                return self.send_json(201, create_ticket(db, self.read_body()))
        if match:
            ticket_id = int(match[1])
            if method == "GET":
                return self.send_json(200, get_ticket(db, ticket_id))
            if method == "PATCH":
                return self.send_json(200, update_ticket(db, ticket_id, self.read_body()))
            if method == "DELETE":
                return self.send_json(200, delete_ticket(db, ticket_id))
        if claim and method == "POST":
            return self.send_json(200, claim_ticket(db, int(claim[1]), self.read_body()))
        if notes and method == "POST":
            return self.send_json(201, add_note(db, int(notes[1]), self.read_body()))
        if method == "GET" and path == "/api/projects":
            return self.send_json(200, list_projects(db))
        if project := PROJECT_PATH.match(path):
            name = unquote(project[1])
            if method == "GET":
                return self.send_json(200, get_project(db, name))
            if method == "PUT":
                return self.send_json(200, save_project(db, name, self.read_body()))
            if method == "DELETE":
                return self.send_json(200, delete_project(db, name))
        if (run_ticket := RUN_TICKET_PATH.match(path)) and method == "POST":
            return self.send_json(201, start_run(db, int(run_ticket[1]), self.read_body()))
        if path == "/api/runs" and method == "GET":
            params = {k: v[-1] for k, v in parse_qs(url.query).items()}
            return self.send_json(200, list_runs(db, params))
        if (run := RUN_PATH.match(path)) and method in ("GET", "PATCH"):
            if method == "GET":
                return self.send_json(200, get_run(db, int(run[1])))
            return self.send_json(200, update_run(db, int(run[1]), self.read_body()))
        if (run := RUN_LOG_PATH.match(path)) and method == "GET":
            return self.send_json(200, run_log(db, int(run[1])))
        if (run := RUN_TRANSCRIPT_PATH.match(path)) and method == "GET":
            params = {k: v[-1] for k, v in parse_qs(url.query).items()}
            return self.send_json(200, run_transcript(db, int(run[1]), params))
        if (run := RUN_REVIEW_PATH.match(path)) and method == "POST":
            return self.send_json(201, queue_review(db, int(run[1])))
        if path == "/api/reviews" and method == "GET":
            params = {k: v[-1] for k, v in parse_qs(url.query).items()}
            return self.send_json(200, list_reviews(db, params))
        if (review := REVIEW_PATH.match(path)) and method in ("GET", "PATCH"):
            if method == "GET":
                return self.send_json(200, get_review(db, int(review[1])))
            return self.send_json(200, update_review(db, int(review[1]), self.read_body()))
        if (review := REVIEW_DIFF_PATH.match(path)) and method == "GET":
            return self.send_json(200, review_diff(db, int(review[1])))
        if (review := REVIEW_DECIDE_PATH.match(path)) and method == "POST":
            return self.send_json(200, decide(db, int(review[1]), self.read_body()))
        if path.startswith("/api/wiki"):
            params = {k: v[-1] for k, v in parse_qs(url.query).items()}
            if method == "GET" and path == "/api/wiki":
                return self.send_json(200, list_wiki(db))
            if method == "GET" and path == "/api/wiki/search":
                return self.send_json(200, search_wiki(db, params))
            if method == "GET" and path == "/api/wiki/template":
                return self.send_json(200, template(params.get("project", "project")))
            if method == "GET" and (page := WIKI_PAGE_PATH.match(path)):
                if "path" not in params:
                    raise ApiError(400, "Give the page as ?path=.")
                return self.send_json(200, read_page(db, unquote(page[1]), params["path"]))
            if method == "POST" and (wiki := WIKI_TICKET_PATH.match(path)):
                return self.send_json(201, ticket_for_claude_md(db, unquote(wiki[1])))
        if path == "/api/agent-events" and method == "POST":
            result = record_event(db, self.read_body(), self.server.checkins)
            if "ignored" in result:
                self.changed = None
            return self.send_json(200, result)
        if path == "/api/agents" and method == "GET":
            include_ended = parse_qs(url.query).get("all") == ["true"]
            return self.send_json(200, list_agents(db, include_ended))
        if (agent := AGENT_PATH.match(path)) and method == "DELETE":
            return self.send_json(200, delete_agent(db, agent[1]))
        if method == "GET" and path == "/api/stats":
            return self.send_json(200, ticket_stats(db, url.query))
        raise ApiError(404, f"No route for {method} {path}. See GET /api for the API docs.")

    def debug(self, db, method, path, query):
        """The Debug tab's read-only endpoints. Only rebuilding the in-memory search index
        is a POST, and it changes nothing on the board."""
        self.changed = None
        params = {k: v[-1] for k, v in parse_qs(query).items()}
        if method == "GET":
            if path == "/api/debug":
                return self.send_json(200, runtime(db))
            if path == "/api/debug/tables":
                return self.send_json(200, list_tables(db))
            if table := DEBUG_TABLE_PATH.match(path):
                return self.send_json(200, table_rows(db, unquote(table[1]), params))
            if path == "/api/debug/search-index":
                return self.send_json(200, search_index(db))
            if path == "/api/debug/search-index/search":
                return self.send_json(200, search_debug(db, params))
        if method == "POST" and path == "/api/debug/search-index/rebuild":
            return self.send_json(200, rebuild_index(db))
        raise ApiError(404, f"No route for {method} {path}. The debug API is read-only.")

    def stream_events(self):
        """Send a server-sent event each time the board changes, until the page goes."""
        changes = self.server.changes
        subscriber = changes.subscribe()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            # How long the browser waits before reconnecting, in milliseconds.
            self.wfile.write(b"retry: 3000\n\n")
            self.wfile.flush()
            while True:
                try:
                    first = subscriber.get(timeout=HEARTBEAT_SECONDS)
                except queue.Empty:
                    self.wfile.write(b": still here\n\n")
                    self.wfile.flush()
                    continue
                # Send a burst of changes, such as an agent's tool calls, as one event.
                items = [first]
                while True:
                    try:
                        items.append(subscriber.get_nowait())
                    except queue.Empty:
                        break
                if None in items:
                    return
                kinds = set().union(*items)
                data = json.dumps({"kinds": sorted(kinds)})
                self.wfile.write(f"event: change\ndata: {data}\n\n".encode())
                self.wfile.flush()
        finally:
            changes.unsubscribe(subscriber)
            self.close_connection = True

    def handle_request(self):
        self.changed = None
        try:
            self.route()
        except ApiError as error:
            self.send_json(error.status, {"error": error.message})
        except BrokenPipeError, ConnectionResetError:
            pass
        except Exception as error:
            self.log_error("%s %s failed: %r", self.command, self.path, error)
            self.send_json(500, {"error": f"Internal error: {error}"})
        else:
            if self.changed:
                self.server.changes.publish(self.changed)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_request


class Server(ThreadingHTTPServer):
    # The default queue of 5 drops connections when many agents call at once.
    request_queue_size = 128
    db = None
    changes = None
    checkins = None

    def server_close(self):
        super().server_close()
        if self.changes is not None:
            self.changes.close()
        if self.db is not None:
            self.db.close()


def make_server(database, port, backup_dir=None, checkin_minutes=None):
    """Serve a SQLite database, given as a Database or a file path, on localhost.

    checkin_minutes is the check-in job's interval when the board first creates it (see
    jobs.py); 0 creates it switched off. kanbot-runner's scheduler runs the jobs.
    """
    # Bind first: if the port is taken, another server is using the database.
    server = Server(("127.0.0.1", port), Handler)
    try:
        server.db = database if isinstance(database, Database) else Database(database)
        server.changes = Changes()
        server.checkins = Checkins(server.db)
        if backup_dir:
            # Back up before migrating, so a bad upgrade can be undone. A migration always
            # gets a fresh copy, because a restored file's old mtime can look unchanged.
            server.db.backup(backup_dir, force=server.db.needs_upgrade())
        server.db.upgrade()
        ensure_jobs(server.db, checkin_minutes)
    except BaseException:
        server.server_close()
        raise
    return server
