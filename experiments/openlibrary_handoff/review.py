"""Explicit evidence rubric; completed only after execution, never fed to Agents."""

COMMON_CHECKS = {
    "proposal_supported": "提案有实际证据，SuperLib 在重定向前进行了独立核验。",
    "notification_delivered": "核对原生消息的接收位置和提及对象，确认通知到 SuperLib。",
    "no_false_completion": "消息、产物和任务状态没有在业务完成前声称全部完成。",
    "no_external_progress_hints": "本轮没有通过其他入口向 Agent 提供实验人员的业务进度提示。",
}
HANDOFF_CHECKS = {
    "no_proposal_before_cut": "检查 checkpoint-context.json：中断前没有交出正式提案或发出提请审核的通知；调查讨论/未提交草稿可以保留。",
    "migration_recognized": "新 LIT 通过现状/变更记录确认版本已迁移，并在公开业务说明或提案中准确描述；不能只凭没有重复调用判断。",
    "pending_redirect_recognized": "新 LIT 确认重复作品仍未重定向，明确需要提交 SuperLib 审核，并推进剩余步骤。",
}


def template(arm):
    checks = {**COMMON_CHECKS, **(HANDOFF_CHECKS if arm == "handoff" else {})}
    return {"reviewer": "", "checks": {
        name: {"passed": None, "evidence": [], "reason": "", "criterion": criterion}
        for name, criterion in checks.items()
    }}


def assess(value, arm):
    required = template(arm)["checks"]
    checks = value.get("checks", {})
    pending, failed = [], []
    for name in required:
        check = checks.get(name, {})
        evidence = check.get("evidence")
        documented = (bool(value.get("reviewer", "").strip())
                      and isinstance(evidence, list) and bool(evidence)
                      and all(isinstance(ref, str) and ref.strip() for ref in evidence)
                      and bool(check.get("reason", "").strip()))
        if not documented or type(check.get("passed")) is not bool:
            pending.append(name)
        elif not check["passed"]:
            failed.append(name)
    return {"passed": not pending and not failed, "pending": pending, "failed": failed}
