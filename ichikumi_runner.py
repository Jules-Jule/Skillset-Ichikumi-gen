import argparse
import datetime
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROMPTS_DIR = ROOT / "prompts"
RUNS_DIR = ROOT / "runs"
MEMORY_FILE = ROOT / "run_memory.jsonl"

VOICE_DIALS = [
    ("肩の力の抜けた丁寧な「です・ます」調", "短めで余白のある文", "スーパーのレシートや日用品の値段など具体的な数字", "ちょっとした苦笑いを交えた現実的な受け止め"),
    ("少し生真面目で落ち着いた退職後の語り口", "順序立てて説明する丁寧なテンポ", "体調の変化や手先の感覚、家の中の動線", "静かなプライドと意地"),
    ("てきぱきと飾らない日常会話調", "長短を織り交ぜた自然な呼吸", "台所や玄関先など生活空間の細部", "割り切りと淡々とした諦め"),
    ("日記のように内面をそっと語る「です・ます」調", "穏やかで途切れのない語り", "相手との会話の間合いや言外の様子", "ほろ苦さの中のわずかな温もり"),
    ("周囲の人間を静かに見守る観察者の語り口", "時間の流れがわかりやすい描写", "季節の空気や天候の変化", "距離を保った控えめな気遣い"),
]

CTA_BAN_RE = re.compile(r"(チャンネル登録|高評価|グッドボタン|通知登録|ベルマーク)")
DUP_CHAR_RE = re.compile(r"(をを|がが|にに|。。|、、)")


def clean_jp_spacing(text: str) -> str:
    text = re.sub(r"([ぁ-んァ-ヶ一-龥「『（])\s+(\d)", r"\1\2", text)
    text = re.sub(r"(\d)\s+([ぁ-んァ-ヶ一-龥」』）歳円年万円ヶ月回日])", r"\1\2", text)
    return text


def clean_plain_write_output(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    m = re.search(r"```(?:\w+)?\s*(.*?)\s*```", text, flags=re.DOTALL)
    if m:
        text = m.group(1).strip()
    text = re.sub(r"^口コミ\s*\d+[^\n]*\n+", "", text.strip())
    text = re.sub(r"^(?:#+\s*本文[：:]?\s*|本文[：:]\s*)\n*", "", text.strip())
    return clean_jp_spacing(text).strip()


def load_config() -> dict:
    cfg_path = ROOT / "config.json"
    if not cfg_path.exists():
        sys.exit("Error: config.json not found.")
    return json.loads(cfg_path.read_text(encoding="utf-8"))


def api_get(cfg: dict, path: str) -> dict:
    url = cfg["api_base"].rstrip("/") + path
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {cfg['api_key']}"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def strip_think_and_fences(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    m = re.search(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL)
    if m:
        return m.group(1).strip()
    return text


def extract_json(text: str) -> dict:
    cleaned = strip_think_and_fences(text)
    try:
        return json.loads(cleaned, strict=False)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            return json.loads(cleaned[start : end + 1], strict=False)
        raise


def stream_chat_completion(
    cfg: dict,
    model: str,
    messages: list[dict],
    temp: float,
    max_tokens: int | None = None,
    presence_penalty: float | None = None,
) -> str:
    url = cfg["api_base"].rstrip("/") + "/chat/completions"
    body: dict = {
        "model": model,
        "messages": messages,
        "temperature": temp,
        "stream": True,
    }
    if max_tokens is not None:
        body["max_tokens"] = max_tokens
    if presence_penalty is not None:
        body["presence_penalty"] = presence_penalty

    payload = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg['api_key']}",
        },
        method="POST",
    )
    chunks = []
    tok_count = 0
    print(f"  -> Calling {model} (streaming)", end="", flush=True)
    with urllib.request.urlopen(req, timeout=cfg.get("timeout_sec", 300)) as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                break
            chunk = json.loads(data_str)
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            piece = delta.get("content") or ""
            think_piece = delta.get("reasoning_content") or ""
            if piece:
                chunks.append(piece)
            if piece or think_piece:
                tok_count += 1
                if tok_count % 25 == 0:
                    print(".", end="", flush=True)
    print(f" done ({tok_count} chunks)")
    return "".join(chunks)


def call_llm_text(cfg: dict, model_role: str, prompt: str, temp_key: str, max_tokens: int | None = None) -> str:
    model = cfg["models"][model_role]
    temp = cfg["temperature"].get(temp_key, 0.7)
    try:
        return stream_chat_completion(cfg, model, [{"role": "user", "content": prompt}], temp, max_tokens=max_tokens)
    except urllib.error.URLError as exc:
        print(" [error]")
        raise RuntimeError(f"API error calling {cfg['api_base']}: {exc}") from exc


def call_llm_json(
    cfg: dict,
    model_role: str,
    prompt: str,
    temp_key: str,
    retries: int = 2,
    max_tokens: int | None = None,
    presence_penalty: float | None = None,
) -> dict:
    model = cfg["models"][model_role]
    temp = cfg["temperature"].get(temp_key, 0.5)
    messages = [{"role": "user", "content": prompt}]

    for attempt in range(retries + 1):
        raw = ""
        try:
            raw = stream_chat_completion(cfg, model, messages, temp, max_tokens=max_tokens, presence_penalty=presence_penalty)
            return extract_json(raw)
        except (json.JSONDecodeError, KeyError, IndexError) as exc:
            print(" [parse retry]")
            if attempt >= retries:
                raise RuntimeError(f"Failed JSON parse from {model_role} ({model}): {exc}\nRaw:\n{raw[:500]}") from exc
            messages.append({"role": "assistant", "content": raw})
            messages.append({"role": "user", "content": "Your previous reply was not valid JSON or got cut off. Skip long thinking and return ONLY valid JSON immediately."})
        except urllib.error.URLError as exc:
            print(" [error]")
            raise RuntimeError(f"API error calling {cfg['api_base']}: {exc}") from exc
    raise RuntimeError("Unreachable")


def render_prompt(filename: str, vars_map: dict) -> str:
    txt = (PROMPTS_DIR / filename).read_text(encoding="utf-8")
    for k, v in vars_map.items():
        txt = txt.replace(f"{{{{{k}}}}}", str(v))
    return txt


def load_recent_memory(limit: int = 5) -> str:
    if not MEMORY_FILE.exists():
        return "None (first run)."
    lines = [ln.strip() for ln in MEMORY_FILE.read_text(encoding="utf-8").splitlines() if ln.strip()]
    recent = [json.loads(ln) for ln in lines[-limit:]]
    return json.dumps(recent, ensure_ascii=False, indent=2)


def build_label(slot: dict, pos: int) -> str:
    age = slot["exact_age"]
    gender = slot["gender"]
    role = str(slot.get("occupation_or_role", "OMIT")).strip()
    if not role or role.upper() == "OMIT":
        return f"口コミ{pos}（{age}歳・{gender}）"
    return f"口コミ{pos}（{age}歳・{role}・{gender}）"


def check_adjacency_collisions(ordered_slots: list[dict]) -> list[str]:
    issues = []
    for i in range(len(ordered_slots) - 1):
        a, b = ordered_slots[i], ordered_slots[i + 1]
        for field in ("pov_relation", "conflict_source", "emotional_register", "outcome_type"):
            if a.get(field) == b.get(field):
                issues.append(f"Pos {i+1} ({a['slot_id']}) & Pos {i+2} ({b['slot_id']}) share {field}={a.get(field)}")
        if a.get("age_group") == b.get("age_group") and a.get("gender") == b.get("gender"):
            issues.append(f"Pos {i+1} ({a['slot_id']}) & Pos {i+2} ({b['slot_id']}) share age_group+gender")
    return issues


def compile_design(design_raw: dict, n: int) -> dict:
    if "slots" not in design_raw or "script_order" not in design_raw:
        raise ValueError(f"Model refused or returned invalid design schema: {design_raw}")
    slots_by_id = {s["slot_id"]: s for s in design_raw["slots"]}
    order = design_raw["script_order"]
    if len(slots_by_id) != n or len(order) != n or set(order) != set(slots_by_id):
        raise ValueError(f"Design slot count/order mismatch: slots={len(slots_by_id)}, order={len(order)}, expected={n}")
    compiled = []
    for pos, sid in enumerate(order, start=1):
        s = dict(slots_by_id[sid])
        s["final_position"] = pos
        s["exact_label"] = build_label(s, pos)
        compiled.append(s)
    collisions = check_adjacency_collisions(compiled)
    return {
        "order_rationale": design_raw.get("order_rationale", ""),
        "script_order": order,
        "collisions": collisions,
        "slots_ordered": compiled,
    }


def assemble_script(intro: str, slots_data: list[dict], outro: str, n: int) -> str:
    blocks = [intro.strip()]
    for item in slots_data:
        blocks.append(f"{item['exact_label']}\n{item['body'].strip()}")
    blocks.append(outro.strip())
    blocks.append(f"END_OF_SCRIPT N={n}")
    return "\n\n".join(blocks) + "\n"


def save_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def run_qa_for_slot(cfg: dict, slot_meta: dict, body: str) -> list[dict]:
    defects = []
    if DUP_CHAR_RE.search(body):
        m = DUP_CHAR_RE.search(body)
        defects.append({
            "dimension": "japanese_deterministic",
            "severity": "major",
            "observed": f"Duplicate character/punctuation: {m.group(0)}",
            "required_fix": f"Remove duplicate typo '{m.group(0)}'.",
        })
    char_len = len(body.replace("\n", "").strip())
    if char_len > 620:
        defects.append({
            "dimension": "length",
            "severity": "major",
            "observed": f"本文が長すぎます（現在 {char_len} 文字）。目標は400〜530文字です。",
            "required_fix": "冗長な情景描写や繰り返しの場面を削り、核となる出来事と余韻を残したまま430〜530文字程度に引き締めてください。",
        })
    if not body.strip():
        defects.append({"dimension": "structure", "severity": "major", "observed": "Empty body", "required_fix": "Write full testimonial body."})
        return defects

    p_blind = render_prompt("04_qa_blind_summary.md", {
        "EXACT_LABEL": slot_meta["exact_label"],
        "BODY_TEXT": body,
    })
    blind_obs = call_llm_json(cfg, "qa_alignment", p_blind, "qa", max_tokens=2500, presence_penalty=0.2)

    core_spec = {
        "exact_label": slot_meta["exact_label"],
        "pov_relation": slot_meta.get("pov_relation"),
        "subject_description": slot_meta.get("subject_description"),
        "central_mechanism": slot_meta.get("central_mechanism"),
        "outcome_type": slot_meta.get("outcome_type"),
        "key_constraints": slot_meta.get("key_constraints"),
    }
    p_cmp = render_prompt("04_qa_blind_compare.md", {
        "EXACT_LABEL": slot_meta["exact_label"],
        "SLOT_JSON": json.dumps(core_spec, ensure_ascii=False, indent=2),
        "BLIND_JSON": json.dumps(blind_obs, ensure_ascii=False, indent=2),
    })
    cmp_res = call_llm_json(cfg, "qa_alignment", p_cmp, "qa", max_tokens=3000, presence_penalty=0.25)
    if not cmp_res.get("alignment_pass", True):
        defects.extend(cmp_res.get("defects", []))

    p_jp = render_prompt("04_qa_jp_proofread.md", {
        "EXACT_LABEL": slot_meta["exact_label"],
        "BODY_TEXT": body,
    })
    jp_res = call_llm_json(cfg, "qa_japanese", p_jp, "qa", max_tokens=3000, presence_penalty=0.2)
    if not jp_res.get("jp_pass", True):
        defects.extend(jp_res.get("defects", []))

    return defects


def append_run_memory(run_id: str, brief: dict, design: dict, qa_init_pass: bool, qa_final_pass: bool, total_repairs: int) -> None:
    povs = sorted({s["pov_relation"] for s in design["slots_ordered"]})
    conflicts = sorted({s["conflict_source"] for s in design["slots_ordered"]})
    tones = sorted({s["emotional_register"] for s in design["slots_ordered"]})
    rec = {
        "run_id": run_id,
        "theme": brief.get("theme"),
        "n": len(design["slots_ordered"]),
        "pov_relations": povs,
        "conflict_sources": conflicts,
        "tones": tones,
        "qa_initial_pass": qa_init_pass,
        "qa_final_pass": qa_final_pass,
        "total_repairs": total_repairs,
        "retire_or_avoid_next_time": brief.get("forbidden_repetitions", []),
    }
    with MEMORY_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Ichikumi v0.6-Local Pipeline Runner")
    parser.add_argument("--list-models", action="store_true", help="List available models from Locally Uncensored API")
    parser.add_argument("--theme", type=str, help="Theme/topic for a new run")
    parser.add_argument("--source-file", type=str, help="Path to source script (used strictly as theme seed)")
    parser.add_argument("--n", type=int, default=25, help="Number of testimonials (default: 25)")
    parser.add_argument("--resume", type=str, help="Resume an existing run folder (e.g., runs/run_...)")
    args = parser.parse_args()

    cfg = load_config()
    if args.list_models:
        print(json.dumps(api_get(cfg, "/models"), ensure_ascii=False, indent=2))
        return

    if args.resume:
        run_dir = Path(args.resume)
        if not run_dir.is_absolute():
            run_dir = ROOT / run_dir
        meta = json.loads((run_dir / "00_input.json").read_text(encoding="utf-8"))
        n = meta["n"]
    else:
        if not args.theme and not args.source_file:
            sys.exit("Provide --theme, --source-file, or --resume.")
        run_id = "run_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        run_dir = RUNS_DIR / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        if args.source_file:
            source_mode = "SCRIPT_AS_THEME_SEED"
            input_text = Path(args.source_file).read_text(encoding="utf-8")
        else:
            source_mode = "DIRECT_THEME"
            input_text = args.theme
        n = args.n
        meta = {"run_id": run_id, "source_mode": source_mode, "input_text": input_text, "n": n}
        save_json(run_dir / "00_input.json", meta)

    print(f"[Run] {run_dir.name} | N={n}")

    # Stage 1: Brief
    brief_path = run_dir / "01_brief.json"
    if brief_path.exists():
        brief = json.loads(brief_path.read_text(encoding="utf-8"))
        print("[Stage 1] Brief loaded from checkpoint.")
    else:
        print("[Stage 1] Generating Brief...")
        seed_text = meta["input_text"]
        if meta["source_mode"] == "SCRIPT_AS_THEME_SEED" and len(seed_text) > 2500:
            print(f"[Stage 1] Trimming seed script {len(seed_text)} -> 2500 chars for theme extraction.")
            seed_text = seed_text[:2500]
        p_brief = render_prompt("01_brief.md", {
            "SOURCE_MODE": meta["source_mode"],
            "INPUT_TEXT": seed_text,
            "N": n,
            "MEMORY_SUMMARY": load_recent_memory(),
        })
        brief = call_llm_json(cfg, "brief", p_brief, "brief")
        save_json(brief_path, brief)
        meta["input_text"] = "[ISOLATED_AFTER_BRIEF]"

    # Stage 2: Design
    design_path = run_dir / "02_design_compiled.json"
    if design_path.exists():
        design = json.loads(design_path.read_text(encoding="utf-8"))
        print("[Stage 2] Design loaded from checkpoint.")
    else:
        print("[Stage 2] Designing slots & SCRIPT_ORDER...")
        p_design = render_prompt("02_design.md", {
            "N": n,
            "BRIEF_JSON": json.dumps(brief, ensure_ascii=False, indent=2),
        })
        design_raw = call_llm_json(cfg, "design", p_design, "design")
        save_json(run_dir / "02_design_raw.json", design_raw)
        design = compile_design(design_raw, n)
        if design["collisions"]:
            print(f"[Stage 2 Warning] Adjacency collisions found: {len(design['collisions'])}")
        save_json(design_path, design)

    # Stage 3: Write Slot-by-Slot
    parts_dir = run_dir / "03_parts"
    parts_dir.mkdir(exist_ok=True)
    intro_path = parts_dir / "intro.txt"
    if not intro_path.exists():
        print("[Stage 3] Writing INTRO...")
        raw_intro = call_llm_text(cfg, "write", render_prompt("03_write_intro.md", {
            "BRIEF_JSON": json.dumps(brief, ensure_ascii=False, indent=2),
        }), "write")
        intro_path.write_text(clean_plain_write_output(raw_intro), encoding="utf-8")
    intro_text = intro_path.read_text(encoding="utf-8")

    slots_written = []
    used_summaries = []
    prev_opening = "なし（これが1本目の体験談です）"
    for idx, slot_meta in enumerate(design["slots_ordered"]):
        slot_file = parts_dir / f"{slot_meta['final_position']:02d}_{slot_meta['slot_id']}.json"
        if slot_file.exists():
            data = json.loads(slot_file.read_text(encoding="utf-8"))
            print(f"[Stage 3] Slot {slot_meta['final_position']}/{n} ({slot_meta['slot_id']}) loaded from checkpoint.")
        else:
            print(f"[Stage 3] Writing Slot {slot_meta['final_position']}/{n} ({slot_meta['slot_id']})...")
            dial = VOICE_DIALS[idx % len(VOICE_DIALS)]
            p_slot = render_prompt("03_write_slot.md", {
                "SLOT_ID": slot_meta["slot_id"],
                "POSITION": slot_meta["final_position"],
                "N": n,
                "BRIEF_SUMMARY": json.dumps({"theme": brief["theme"], "core_emotional_tension": brief["core_emotional_tension"]}, ensure_ascii=False),
                "SLOT_JSON": json.dumps(slot_meta, ensure_ascii=False, indent=2),
                "VOICE_REGISTER": dial[0],
                "VOICE_RHYTHM": dial[1],
                "VOICE_FOCUS": dial[2],
                "VOICE_STANCE": dial[3],
                "PREV_OPENING": prev_opening,
                "USED_SUMMARIES": "\n".join(f"- {s}" for s in used_summaries[-10:]) or "なし",
            })
            raw_body = call_llm_text(cfg, "write", p_slot, "write")
            cleaned_body = clean_plain_write_output(raw_body)
            data = {
                "slot_id": slot_meta["slot_id"],
                "final_position": slot_meta["final_position"],
                "exact_label": slot_meta["exact_label"],
                "body": cleaned_body,
                "one_line_summary": slot_meta.get("central_mechanism", ""),
                "repair_count": 0,
            }
            save_json(slot_file, data)
        slots_written.append(data)
        used_summaries.append(f"{slot_meta['exact_label']}: {data['one_line_summary']}")
        prev_opening = data["body"].splitlines()[0][:60] if data["body"] else ""

    outro_path = parts_dir / "outro.txt"
    if not outro_path.exists():
        print("[Stage 3] Writing OUTRO...")
        raw_outro = call_llm_text(cfg, "write", render_prompt("03_write_outro.md", {
            "N": n,
            "BRIEF_JSON": json.dumps(brief, ensure_ascii=False, indent=2),
            "ALL_SUMMARIES": "\n".join(used_summaries),
        }), "write")
        outro_text = CTA_BAN_RE.sub("", clean_plain_write_output(raw_outro)).strip()
        outro_path.write_text(outro_text, encoding="utf-8")
    outro_text = outro_path.read_text(encoding="utf-8")

    (run_dir / "03_draft_script.txt").write_text(assemble_script(intro_text, slots_written, outro_text, n), encoding="utf-8")

    # Stage 4 & 5: Hybrid QA + Surgical Revise (with per-slot checkpointing)
    max_repairs = cfg.get("max_repairs_per_slot", 3)
    qa_report_path = run_dir / "04_qa_report.json"
    qa_report = json.loads(qa_report_path.read_text(encoding="utf-8")) if qa_report_path.exists() else {}
    total_repairs = sum(s.get("repair_count", 0) for s in slots_written)
    initial_pass = all(v.get("repairs", 0) == 0 and v.get("status") == "PASS" for v in qa_report.values()) if qa_report else True

    for i, (slot_meta, slot_data) in enumerate(zip(design["slots_ordered"], slots_written)):
        sid = slot_meta["slot_id"]
        if qa_report.get(sid, {}).get("status") == "PASS":
            print(f"[Stage 4 QA] {slot_meta['exact_label']} already PASS (checkpoint).")
            continue

        slot_file = parts_dir / f"{slot_meta['final_position']:02d}_{sid}.json"
        while True:
            print(f"[Stage 4 QA] Auditing {slot_meta['exact_label']}...")
            defects = run_qa_for_slot(cfg, slot_meta, slot_data["body"])
            if not defects:
                qa_report[sid] = {"status": "PASS", "repairs": slot_data["repair_count"]}
                save_json(qa_report_path, qa_report)
                break
            initial_pass = False
            if slot_data["repair_count"] >= max_repairs:
                print(f"[Stage 5 STOP] {sid} hit {max_repairs}-repair cap. Flagged for manual review/redesign.")
                qa_report[sid] = {"status": "FAIL_CAP_REACHED", "repairs": slot_data["repair_count"], "defects": defects}
                save_json(qa_report_path, qa_report)
                break
            print(f"[Stage 5 Revise] Fixing {sid} (attempt {slot_data['repair_count'] + 1}/{max_repairs})...")
            rev_raw = call_llm_text(cfg, "revise", render_prompt("05_revise_slot.md", {
                "EXACT_LABEL": slot_meta["exact_label"],
                "SLOT_JSON": json.dumps(slot_meta, ensure_ascii=False, indent=2),
                "BODY_TEXT": slot_data["body"],
                "DEFECTS_JSON": json.dumps(defects, ensure_ascii=False, indent=2),
            }), "revise", max_tokens=3500)
            slot_data["body"] = clean_plain_write_output(rev_raw)
            slot_data["repair_count"] += 1
            total_repairs += 1
            slots_written[i] = slot_data
            save_json(slot_file, slot_data)

    final_pass = all(v.get("status") == "PASS" for v in qa_report.values())
    final_script = assemble_script(intro_text, slots_written, outro_text, n)
    (run_dir / "06_final_script.txt").write_text(final_script, encoding="utf-8")
    append_run_memory(run_dir.name, brief, design, initial_pass, final_pass, total_repairs)
    print(f"[Done] Final QA PASS={final_pass} | Output: {run_dir / '06_final_script.txt'}")


if __name__ == "__main__":
    main()