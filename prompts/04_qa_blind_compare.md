Keep your internal reasoning under 150 words and output ONLY the concise JSON immediately.

Compare the BLIND OBSERVATION of {{EXACT_LABEL}} against the CORE DESIGN SPEC.

CORE DESIGN SPEC:
{{SLOT_JSON}}

BLIND OBSERVATION:
{{BLIND_JSON}}

JUDGMENT RULES:
- Stories SHOW relationship, mechanism, and outcome naturally. Never demand English enum words or exact keyword phrasing.
- Do NOT fail a story merely because minor details like `household_type` or `time_span` are implied rather than stated explicitly.
- Flag a MAJOR defect ONLY for genuine contradictions:
  1. POV mismatch (e.g., spec says `neighbor` or `adult_child`, but narrator writes as `self`).
  2. Mechanism/Outcome reversal (e.g., spec says `no_improvement`, but ends in complete miracle rescue).
  3. Impossible age/year math (e.g., 81-year-old son caring for 78-year-old mother) or fabricated exact pension/insurance/medical/facility fees.
  4. Impossible omniscience when `pov_relation != self` (stating unseen private thoughts/rooms as certain fact).

If no genuine contradiction exists, return `{"alignment_pass": true, "defects": []}`.
Output ONLY valid JSON:
{
  "alignment_pass": true,
  "defects": [
    {
      "dimension": "alignment|logic|factual",
      "severity": "major",
      "observed": "concise contradiction",
      "required_fix": "concise fix instruction"
    }
  ]
}