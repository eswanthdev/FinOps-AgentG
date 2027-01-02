"""Which workspaces a person may open (owner's decision, 27 December 2026).

Access is by workspace and whole: someone given Kubernetes sees all of Kubernetes, and nothing of a workspace they were not given.
A person with no entry may open every workspace, so nobody's access changes until an administrator sets it. An administrator
always has every workspace, so the people who manage access can never be shut out. Kept in the state database by the sign-in
service's id for the person; the server decides on every request, never the page.
"""
from __future__ import annotations

from datetime import datetime, timezone

from .access import ROLES

WORKSPACES = ("aws", "azure", "gcp", "kubernetes", "ai", "saas")
NAMES = {"aws": "AWS", "azure": "Azure", "gcp": "Google Cloud", "kubernetes": "Kubernetes", "ai": "AI providers", "saas": "SaaS"}
# Asked by every page whatever the workspace; each answers only with what the person may see.
OPEN = ("/api/home", "/api/status", "/api/users")
KUBERNETES = ("/api/k8s/", "/api/kubernetes")
AI = ("/api/ai-providers",)
SAAS = ("/api/saas",)


def clean(chosen) -> tuple[str, ...]:
    if not isinstance(chosen, list) or not chosen or any(w not in WORKSPACES for w in chosen):
        raise ValueError("Choose at least one workspace: AWS, Azure, Google Cloud, Kubernetes, AI providers or SaaS.")
    return tuple(w for w in WORKSPACES if w in chosen)


def stored(conn) -> dict[str, tuple[str, ...]]:
    return {row[0]: tuple(w for w in row[1].split(",") if w in WORKSPACES) for row in conn.execute("SELECT user_id, workspaces FROM user_workspaces")}


def allowed(conn, context) -> tuple[str, ...]:
    """The workspaces this signed-in person may open."""
    if context is None or "owner" in ROLES[context.role]:
        return WORKSPACES
    row = conn.execute("SELECT workspaces FROM user_workspaces WHERE user_id = ?", (context.user_id,)).fetchone()
    return tuple(w for w in row[0].split(",") if w in WORKSPACES) if row else WORKSPACES


def save(conn, user_id: str, chosen, by: str) -> tuple[str, ...]:
    picked = clean(chosen)
    if picked == WORKSPACES:  # every workspace is the same as no entry, and then includes any workspace added later
        conn.execute("DELETE FROM user_workspaces WHERE user_id = ?", (user_id,))
    else:
        conn.execute("INSERT OR REPLACE INTO user_workspaces(user_id, workspaces, updated_at, updated_by) VALUES (?, ?, ?, ?)",
                     (user_id, ",".join(picked), datetime.now(timezone.utc).isoformat(timespec="seconds"), by))
    conn.commit()
    return picked


def needed(path: str, cloud: str, method: str = "GET") -> tuple[str, ...]:
    """The workspaces a request belongs to; holding any one of them is enough. Empty: open to every signed-in person.

    Kubernetes pages name the cloud of the cluster they show, and a cloud's own Kubernetes tab reads the same routes, so those
    are open to either. The AI providers page also reads each cloud's AI cost. Everything else belongs to the cloud it names."""
    if path in OPEN or path.startswith("/api/users/"):
        return ()
    if path.startswith(KUBERNETES) or (method == "POST" and path.startswith("/api/decisions")):  # a decision on a Kubernetes card: the route checks which
        return ("kubernetes", cloud)
    if path.startswith(AI):
        return ("ai",)
    if path in ("/api/ai-costs", "/api/ai-costs/now"):
        return ("ai", cloud)
    if path.startswith(SAAS):
        return ("saas",)
    return (cloud,)


def check(conn, context, path: str, cloud: str, method: str = "GET") -> tuple[str, ...]:
    """Refuses a request for a workspace the person was not given. Returns what they may open."""
    may = allowed(conn, context)
    need = needed(path, cloud, method)
    if need and not set(need) & set(may):
        raise PermissionError(refusal(need[-1] if len(need) > 1 and need[0] == "kubernetes" and path.startswith("/api/decisions") else need[0]))
    return may


def refusal(workspace: str) -> str:
    return f"You do not have access to the {NAMES[workspace]} workspace. An administrator can give it on the People page."
