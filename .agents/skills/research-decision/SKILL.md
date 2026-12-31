---
name: research-decision
description: "用於研究、規劃、研究或決策文件，以及有限範圍的程式庫事實查找。當需要整理與標記證據、比較提案和已決事項、維護決策索引、定義驗收條件或追蹤研究缺口時使用。"
---

# Research and document workflow

Load this skill only for research, planning, document-only updates, or bounded repository fact finding. AGENTS.md remains the short rule entry point; required reading and gates there take priority.

1. Inspect the current branch, dirty files, relevant manual and existing evidence before asking anything. Ask only questions that are currently decidable; state a recommendation and what evidence would change it. Resolve terminology, units, interfaces and acceptance numbers before proposing implementation.
2. Keep one source-backed decision index. Separate settled user choices, proposals, external/source-supported facts, inference, and project-validated evidence. Every evidence item needs source/version/location, conditions, limitations, unknowns and next gate. Do not promote a user report to measured evidence.
3. Plan a vertical slice with a frozen baseline, independent input/ground-truth split, observable output, numeric pass/fail thresholds and rollback boundary. For implementation work use red → green → refactor, then compare against an independent baseline; do not use that workflow to bypass authorization or run work the user prohibited.
4. Route work by task: reserve the strongest available planning/reasoning capability for architecture, risk and numeric tradeoffs; use lower-cost capability for bounded routine work with explicit acceptance. Escalate after repeated failed attempts or a changed assumption, not because a quota or subscription period is nearly over. Prefer an independent reviewer from another provider family; preserve the provider roster, restrictions and existing hard gates. Never bake a vendor, tool, price or current limit into project policy without a dated, sourced decision.
5. For batches, use cheap deterministic rules to prefilter and sample-review before expensive work. Parallel tasks need isolated worktrees, inputs and outputs; preflight environment, capacity and ownership first. Use only officially authorized tools for background fact checking, record source and retrieval date, and keep external facts separate from project validation.
6. Before ending, check changed-file scope, relative links, wording of decisions versus proposals, and evidence labels. Do only the checks authorized for this task; no installs or experiments by implication.
7. At phase start, before commit, and before stopping, persist the smallest traceable handoff record. Re-read it and check owner, active process, version and evidence before choosing skip/resume/blocked/unknown. Context compression, quota reset, and old reports never authorize reruns; never infer one provider's quota state from another provider.
