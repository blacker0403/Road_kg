---
skill_id: async_hitl_workflow
description: 后台计算、取消、批量通知和人工确认卡的处理步骤
---
长计算用 submit_background_job，告知用户 job_id 和提交范围。受理后可以并行查资料，等待下一轮宿主通知，避免轮询。
逐项核对 pending_events。取消用 manage_background_job 的 cancel，取回用 result。只交付当前范围内已封存的成果，作业和人工确认回执本身不列入 deliverables。
需要人判断时用 request_human_confirmation 提交问题、证据和幂等键。只有宿主能作决定。超时保留 L1 初筛或暂停依赖步骤，按 checks.md 逐项复核。
