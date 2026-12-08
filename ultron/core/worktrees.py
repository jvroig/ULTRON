"""Git worktree planning, preflight, provisioning, rollback, and teardown."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from .constants import PRIME_ID, VALID_WORKSPACES
from .utils import now_iso


class WorktreesMixin:
    """Git worktree lifecycle methods for UltronCore."""

    @staticmethod
    def _git_run(args: List[str], cwd: Path, timeout: int = 30) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )

    def _resolve_team_worktree_plan(self, team: Mapping[str, Any]) -> Dict[str, Any]:
        clean_team = team["slug"]
        raw_team_target = str(team.get("target_repo_abs") or "").strip()
        team_target_dir = Path(raw_team_target).resolve() if raw_team_target else self.repo_root.resolve()
        if not team_target_dir.is_dir():
            raise ValueError(
                f"Cannot provision branch worktree for team '{clean_team}': "
                f"target directory '{team_target_dir}' does not exist."
            )
        top_res = self._git_run(["rev-parse", "--show-toplevel"], cwd=team_target_dir)
        if top_res.returncode != 0 or not top_res.stdout.strip():
            raise ValueError(
                f"Cannot provision branch worktree for team '{clean_team}': "
                f"'{team_target_dir}' is not inside a Git repository."
            )
        worktree_repo = Path(top_res.stdout.strip()).resolve()
        head_res = self._git_run(["rev-parse", "--verify", "HEAD"], cwd=worktree_repo)
        if head_res.returncode != 0:
            raise ValueError(
                f"Cannot provision branch worktree for team '{clean_team}': "
                f"Git repository '{worktree_repo}' has no commits (unborn HEAD)."
            )
        worktree_path = (self.runtime_dir / "worktrees" / clean_team).resolve()
        branch = f"ultron/{clean_team}"
        gcd_res = self._git_run(["rev-parse", "--git-common-dir"], cwd=worktree_repo)
        raw_gcd = gcd_res.stdout.strip() if gcd_res.returncode == 0 and gcd_res.stdout.strip() else ".git"
        gcd_path = Path(raw_gcd)
        git_common_dir = str(gcd_path.resolve() if gcd_path.is_absolute() else (worktree_repo / gcd_path).resolve())

        role_targets: Dict[str, str] = {}
        for r in team["roles"]:
            r_slug = r["role"]
            raw_r_target = str(r.get("target_repo_abs") or "").strip()
            r_target_dir = Path(raw_r_target).resolve() if raw_r_target else team_target_dir
            if not r_target_dir.is_dir():
                raise ValueError(
                    f"Cannot provision branch worktree for '{r['agent_id']}': "
                    f"target directory '{r_target_dir}' does not exist."
                )
            try:
                subpath = r_target_dir.relative_to(worktree_repo)
            except ValueError as exc:
                raise ValueError(
                    f"Cannot provision branch worktree for team '{clean_team}': "
                    f"role '{r['agent_id']}' targets '{r_target_dir}' outside team Git repository '{worktree_repo}'."
                ) from exc
            effective_target_abs = (worktree_path / subpath) if subpath != Path(".") else worktree_path
            role_targets[r_slug] = str(effective_target_abs)

        return {
            "team_slug": clean_team,
            "worktree_path": str(worktree_path),
            "worktree_branch": branch,
            "worktree_repo": str(worktree_repo),
            "git_common_dir": git_common_dir,
            "role_targets": role_targets,
        }

    def _preflight_worktrees(self, team: Mapping[str, Any]) -> Dict[str, Any]:
        if not shutil.which("git"):
            raise RuntimeError("git executable not found in PATH; required for workspace_mode='branch'.")
        plan = self._resolve_team_worktree_plan(team)
        clean_team = plan["team_slug"]
        wt_path = Path(plan["worktree_path"])
        wt_repo = Path(plan["worktree_repo"])
        branch = plan["worktree_branch"]
        if wt_path.exists():
            raise ValueError(
                f"Cannot provision branch worktree for team '{clean_team}': worktree path '{wt_path}' already exists on disk. "
                f"Clean or remove it first (e.g., from a preserved dirty worktree)."
            )
        list_res = self._git_run(["worktree", "list", "--porcelain"], cwd=wt_repo)
        if list_res.returncode != 0:
            raise RuntimeError(
                f"git worktree list failed in '{wt_repo}': {(list_res.stderr or list_res.stdout).strip()}"
            )
        branch_to_wt: Dict[str, str] = {}
        cur_wt = ""
        for line in list_res.stdout.splitlines():
            if line.startswith("worktree "):
                cur_wt = line[len("worktree "):].strip()
            elif line.startswith("branch "):
                ref = line[len("branch "):].strip()
                if cur_wt:
                    branch_to_wt[ref] = cur_wt
            elif not line.strip():
                cur_wt = ""
        full_ref = f"refs/heads/{branch}"
        if full_ref in branch_to_wt:
            existing_wt = branch_to_wt[full_ref]
            raise ValueError(
                f"Cannot provision branch worktree for team '{clean_team}': "
                f"branch '{branch}' is already checked out at '{existing_wt}'."
            )
        ref_res = self._git_run(["show-ref", "--verify", "--quiet", full_ref], cwd=wt_repo)
        plan["branch_exists"] = ref_res.returncode == 0
        return plan

    def _provision_team_worktree(self, plan: Mapping[str, Any]) -> Dict[str, Any]:
        clean_team = str(plan["team_slug"])
        wt_path = Path(plan["worktree_path"])
        wt_repo = Path(plan["worktree_repo"])
        branch = str(plan["worktree_branch"])
        branch_exists = bool(plan.get("branch_exists", False))
        wt_path.parent.mkdir(parents=True, exist_ok=True)
        if branch_exists:
            cmd = ["worktree", "add", str(wt_path), branch]
            branch_created = False
        else:
            cmd = ["worktree", "add", "-b", branch, str(wt_path), "HEAD"]
            branch_created = True
        res = self._git_run(cmd, cwd=wt_repo, timeout=60)
        if res.returncode != 0:
            err_detail = (res.stderr or res.stdout).strip()
            raise RuntimeError(
                f"Failed to provision git worktree for team '{clean_team}' at '{wt_path}' "
                f"(branch '{branch}'): {err_detail}"
            )
        return {
            **plan,
            "branch_created": branch_created,
        }

    def _rollback_worktree(self, provisioned: Optional[Mapping[str, Any]]) -> Dict[str, str]:
        if not provisioned:
            return {}
        errors: Dict[str, str] = {}
        clean_team = str(provisioned["team_slug"])
        wt_path = Path(provisioned["worktree_path"])
        wt_repo = Path(provisioned["worktree_repo"])
        branch = str(provisioned["worktree_branch"])
        branch_created = bool(provisioned.get("branch_created", False))
        wt_errs: List[str] = []
        if wt_path.exists():
            rm_res = self._git_run(
                ["worktree", "remove", "--force", str(wt_path)], cwd=wt_repo, timeout=60
            )
            if rm_res.returncode != 0 or wt_path.exists():
                try:
                    if wt_path.exists():
                        shutil.rmtree(wt_path)
                except OSError as exc:
                    wt_errs.append(f"rmtree failed: {exc}")
                self._git_run(["worktree", "prune"], cwd=wt_repo, timeout=30)
        elif wt_repo.is_dir():
            self._git_run(["worktree", "prune"], cwd=wt_repo, timeout=30)
        if branch_created and wt_repo.is_dir():
            br_res = self._git_run(["branch", "-D", branch], cwd=wt_repo, timeout=30)
            if br_res.returncode != 0:
                detail = (br_res.stderr or br_res.stdout).strip()
                if "not found" not in detail.lower():
                    wt_errs.append(f"branch -D '{branch}' failed: {detail}")
        if wt_errs:
            errors[clean_team] = "; ".join(wt_errs)
        try:
            if wt_path.parent.is_dir() and not any(wt_path.parent.iterdir()):
                wt_path.parent.rmdir()
        except OSError:
            pass
        return errors

    def _teardown_team_worktrees(
        self,
        teams_affected: List[str],
        sessions: Mapping[str, Any],
        skip_agent_ids: Set[str],
        force_worktree: bool = False,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, str]]:
        affected_set = set(teams_affected)
        removed: List[Dict[str, Any]] = []
        preserved_dirty: List[Dict[str, Any]] = []
        errors: Dict[str, str] = {}
        parent_dirs: Set[Path] = set()
        cleared_agent_ids: Set[str] = set()

        # Group by (team_slug, worktree_path) so a shared team worktree is processed once,
        # and skip any team that still has an agent in skip_agent_ids (partial stop failure).
        teams_with_skipped: Set[str] = set()
        grouped: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for aid, entry in sorted(sessions.get("agents", {}).items()):
            if aid == PRIME_ID or "/" not in aid:
                continue
            t_slug = aid.split("/", 1)[0]
            if t_slug not in affected_set:
                continue
            if aid in skip_agent_ids:
                teams_with_skipped.add(t_slug)
            wt_path_str = str(entry.get("worktree_path") or "").strip()
            if not wt_path_str:
                continue
            key = (t_slug, wt_path_str)
            grp = grouped.setdefault(
                key,
                {
                    "team_slug": t_slug,
                    "worktree_path": wt_path_str,
                    "worktree_branch": str(entry.get("worktree_branch") or "").strip(),
                    "worktree_repo": str(entry.get("worktree_repo") or "").strip(),
                    "agent_ids": [],
                },
            )
            grp["agent_ids"].append(aid)

        for (t_slug, wt_path_str), grp in sorted(grouped.items()):
            if t_slug in teams_with_skipped:
                continue
            wt_branch = grp["worktree_branch"]
            wt_repo_str = grp["worktree_repo"]
            wt_path = Path(wt_path_str)
            wt_repo = Path(wt_repo_str) if wt_repo_str else self.repo_root
            parent_dirs.add(wt_path.parent)

            if not wt_path.exists():
                if wt_repo.is_dir():
                    self._git_run(["worktree", "prune"], cwd=wt_repo, timeout=30)
                cleared_agent_ids.update(grp["agent_ids"])
                continue

            st_res = self._git_run(["status", "--porcelain"], cwd=wt_path, timeout=30)
            is_clean = st_res.returncode == 0 and not st_res.stdout.strip()
            if is_clean:
                rm_res = self._git_run(["worktree", "remove", str(wt_path)], cwd=wt_repo, timeout=60)
                if rm_res.returncode != 0:
                    errors[t_slug] = (rm_res.stderr or rm_res.stdout).strip() or f"git worktree remove exited {rm_res.returncode}"
                else:
                    cleared_agent_ids.update(grp["agent_ids"])
                    removed.append({
                        "team_slug": t_slug,
                        "worktree_path": wt_path_str,
                        "worktree_branch": wt_branch,
                        "worktree_repo": wt_repo_str,
                    })
            else:
                reason = (
                    "uncommitted or untracked changes"
                    if st_res.returncode == 0
                    else f"git status failed: {(st_res.stderr or st_res.stdout).strip() or f'exit {st_res.returncode}'}"
                )
                if force_worktree:
                    rm_res = self._git_run(["worktree", "remove", "--force", str(wt_path)], cwd=wt_repo, timeout=60)
                    if rm_res.returncode != 0:
                        errors[t_slug] = (rm_res.stderr or rm_res.stdout).strip() or f"git worktree remove --force exited {rm_res.returncode}"
                    else:
                        cleared_agent_ids.update(grp["agent_ids"])
                        removed.append({
                            "team_slug": t_slug,
                            "worktree_path": wt_path_str,
                            "worktree_branch": wt_branch,
                            "worktree_repo": wt_repo_str,
                            "forced": True,
                        })
                else:
                    preserved_dirty.append({
                        "team_slug": t_slug,
                        "worktree_path": wt_path_str,
                        "worktree_branch": wt_branch,
                        "worktree_repo": wt_repo_str,
                        "reason": reason,
                    })

        if cleared_agent_ids:
            with self._lock(exclusive=True):
                cur_sessions = self._read_sessions_unlocked()
                changed = False
                for aid in cleared_agent_ids:
                    a_entry = cur_sessions.get("agents", {}).get(aid)
                    if isinstance(a_entry, dict):
                        for wt_key in ("worktree_path", "worktree_branch", "worktree_repo"):
                            if a_entry.pop(wt_key, None) is not None:
                                changed = True
                if changed:
                    self._write_sessions_unlocked(cur_sessions)

        for p_dir in parent_dirs:
            try:
                if p_dir.is_dir() and not any(p_dir.iterdir()):
                    p_dir.rmdir()
            except OSError:
                pass

        return removed, preserved_dirty, errors
