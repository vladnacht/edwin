"""GitHub tools (repositories, issues, pull requests, workflow runs, notifications) through the owner's OAuth connection."""

from typing import Any

import httpx
from claude_agent_sdk import tool

from . import integrations

API = "https://api.github.com"


def _ok(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _err(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "is_error": True}


async def _github(method: str, path: str, **kwargs) -> Any:
    try:
        token = await integrations.access_token("github")
    except integrations.NotConfigured:
        raise RuntimeError("GitHub n'est pas connecté : Réglages → Connexions → GitHub.")
    async with httpx.AsyncClient(timeout=30) as http:
        r = await http.request(method, f"{API}{path}", headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}, **kwargs)
    if r.status_code >= 400:
        try:
            detail = r.json().get("message", r.text[:200])
        except ValueError:
            detail = r.text[:200]
        raise RuntimeError(f"GitHub a répondu {r.status_code} : {detail}")
    return r.json() if r.content else {}


@tool("github_repos", "The owner's GitHub repositories, most recently pushed first.", {"type": "object", "properties": {"max": {"type": "integer"}}})
async def github_repos(args):
    try:
        repos = await _github("GET", "/user/repos", params={"sort": "pushed", "per_page": int(args.get("max") or 15), "affiliation": "owner,collaborator"})
    except RuntimeError as e:
        return _err(str(e))
    return _ok("\n".join(f"{r['full_name']} · {'privé' if r['private'] else 'public'} · poussé le {r['pushed_at'][:10]} · {r.get('description') or ''}" for r in repos) or "Aucun dépôt.")


@tool("github_issues", "Issues of a repository (owner/name).",
      {"type": "object", "properties": {"repo": {"type": "string"}, "state": {"type": "string", "enum": ["open", "closed", "all"]}, "max": {"type": "integer"}}, "required": ["repo"]})
async def github_issues(args):
    try:
        items = await _github("GET", f"/repos/{args['repo']}/issues", params={"state": args.get("state", "open"), "per_page": int(args.get("max") or 15)})
    except RuntimeError as e:
        return _err(str(e))
    items = [i for i in items if "pull_request" not in i]
    return _ok("\n".join(f"#{i['number']} [{i['state']}] {i['title']} · {i['user']['login']} · {i['updated_at'][:10]} · {i['html_url']}" for i in items) or "Aucune issue.")


@tool("github_pull_requests", "Pull requests of a repository (owner/name).",
      {"type": "object", "properties": {"repo": {"type": "string"}, "state": {"type": "string", "enum": ["open", "closed", "all"]}}, "required": ["repo"]})
async def github_pull_requests(args):
    try:
        items = await _github("GET", f"/repos/{args['repo']}/pulls", params={"state": args.get("state", "open"), "per_page": 15})
    except RuntimeError as e:
        return _err(str(e))
    return _ok("\n".join(f"#{p['number']} [{p['state']}{', fusionnée' if p.get('merged_at') else ''}] {p['title']} · {p['head']['ref']} → {p['base']['ref']} · {p['user']['login']} · {p['html_url']}" for p in items) or "Aucune pull request.")


@tool("github_workflow_runs", "Recent GitHub Actions runs (deployments, CI) of a repository: status and conclusion.",
      {"type": "object", "properties": {"repo": {"type": "string"}, "max": {"type": "integer"}}, "required": ["repo"]})
async def github_workflow_runs(args):
    try:
        data = await _github("GET", f"/repos/{args['repo']}/actions/runs", params={"per_page": int(args.get("max") or 10)})
    except RuntimeError as e:
        return _err(str(e))
    runs = data.get("workflow_runs", [])
    icon = {"success": "✅", "failure": "❌", "cancelled": "⏹", None: "⏳"}
    return _ok("\n".join(f"{icon.get(r.get('conclusion'), '•')} {r['name']} · {r['head_branch']} · {r['status']}{' / ' + r['conclusion'] if r.get('conclusion') else ''} · {r['updated_at'][:16].replace('T', ' ')} · {r['html_url']}" for r in runs) or "Aucune exécution.")


@tool("github_notifications", "The owner's unread GitHub notifications (mentions, reviews, failed workflows…).", {})
async def github_notifications(args):
    try:
        items = await _github("GET", "/notifications", params={"per_page": 20})
    except RuntimeError as e:
        return _err(str(e))
    return _ok("\n".join(f"{n['repository']['full_name']} · {n['subject']['type']} · {n['subject']['title']} · {n['reason']} · {n['updated_at'][:16].replace('T', ' ')}" for n in items) or "Aucune notification non lue.")


@tool("github_create_issue", "Open an issue in a repository (owner/name).",
      {"type": "object", "properties": {"repo": {"type": "string"}, "title": {"type": "string"}, "body": {"type": "string"}}, "required": ["repo", "title"]})
async def github_create_issue(args):
    try:
        issue = await _github("POST", f"/repos/{args['repo']}/issues", json={"title": args["title"], "body": args.get("body", "")})
    except RuntimeError as e:
        return _err(str(e))
    return _ok(f"Issue #{issue['number']} créée : {issue['html_url']}")


TOOLS = [github_repos, github_issues, github_pull_requests, github_workflow_runs, github_notifications, github_create_issue]
