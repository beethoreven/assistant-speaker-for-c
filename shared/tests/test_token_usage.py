"""token 用量：去重、子代理、顧問模型、校正規則、開始到結算的整個流程。"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from assistant_speaker_for_c import features, state, token_report, token_share, token_usage as tu, tokenctl

T0 = datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc)
RESET = "2026-12-26T00:00:00.000Z"


def line(mid, minutes, model="claude-opus-5-5", output=1_000_000, **usage):
    return json.dumps({
        "type": "assistant", "timestamp": (T0 + timedelta(minutes=minutes)).isoformat(),
        "cwd": "/work/demo", "message": {"id": mid, "model": model, "usage": {"output_tokens": output, **usage}},
    })


def write(path, *lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def cost(tmp_path, *lines):
    return tu.collect([write(tmp_path / "a.jsonl", *lines)], T0, T0 + timedelta(days=1))


def test_same_message_counted_once(tmp_path):
    usage = cost(tmp_path, line("m1", 1, output=5), line("m1", 1), line("m1", 2))
    assert usage.calls == 1 and usage.output == 1_000_000 and usage.cost == pytest.approx(20)


def test_only_counts_the_recorded_period(tmp_path):
    path = write(tmp_path / "a.jsonl", line("old", 1), line("in", 20), line("late", 40))
    usage = tu.collect([path], T0 + timedelta(minutes=10), T0 + timedelta(minutes=30))
    assert usage.calls == 1


def test_cache_prices(tmp_path):
    usage = cost(tmp_path, line("m", 1, output=0, input_tokens=1_000_000, cache_read_input_tokens=1_000_000,
                                cache_creation_input_tokens=2_000_000,
                                cache_creation={"ephemeral_1h_input_tokens": 1_000_000}))
    assert usage.cost == pytest.approx(4 + 0.2 + 5 + 8)


def test_advisor_tokens_use_their_own_price(tmp_path):
    parts = [
        {"type": "message", "output_tokens": 1_000_000},
        {"type": "advisor_message", "model": "claude-fable-5-2", "input_tokens": 1_000_000, "output_tokens": 0},
    ]
    usage = cost(tmp_path, line("m", 1, iterations=parts))
    assert usage.models == {"claude-opus-5-5": pytest.approx(20), "claude-fable-5-2": pytest.approx(8)}


def test_long_haiku_and_fast_mode(tmp_path):
    usage = cost(tmp_path, line("h", 1, model="claude-haiku-5-5", output=0, input_tokens=1_000_000),
                 line("f", 2, speed="fast"))
    assert usage.cost == pytest.approx(0.5 + 40)


def test_unknown_model_is_reported_not_dropped(tmp_path):
    usage = cost(tmp_path, line("m", 1, model="claude-new-9"))
    assert usage.unknown == {"claude-new-9": 1} and usage.cost == 0 and usage.output == 1_000_000


def test_price_does_not_mix_up_versions():
    assert tu.price("claude-opus-5-5") != tu.price("claude-opus-5")
    assert tu.price("claude-haiku-4-5-20251001") == tu.PRICES["claude-haiku-4-5"]
    assert tu.price("claude-opus-50") is None


def obs(hours, percent, local, reset=RESET):
    return {"time": (T0 + timedelta(hours=hours)).isoformat(), "week": {"percent": percent, "resets_at": reset, "local": local}}


def test_usage_elsewhere_does_not_lower_the_rate():
    clean = [obs(1, 39, 390)]
    mixed = [*clean, obs(40, 58, 418)]  # 官方多了 19%，本機只多 28：混進別處的用量
    now = T0 + timedelta(hours=41)
    assert tu.rate(mixed, "week", now) == tu.rate(clean, "week", now)
    low, high = tu.rate(clean, "week", now)
    assert low < 10 < high


def test_rate_rises_when_official_is_lower_than_estimated():
    now = T0 + timedelta(hours=41)
    assert tu.rate([obs(1, 10, 50), obs(2, 20, 200)], "week", now)[1] > tu.rate([obs(1, 10, 50)], "week", now)[1]


def test_two_agreeing_intervals_narrow_the_range():
    now = T0 + timedelta(hours=41)
    one, two = tu.rate([obs(1, 20, 200)], "week", now), tu.rate([obs(1, 20, 200), obs(2, 40, 400)], "week", now)
    assert two[1] - two[0] < one[1] - one[0]


def test_small_increase_is_accumulated():
    assert tu.rate([obs(1, 2, 20)], "week", T0 + timedelta(hours=2)) is None
    assert len(tu.intervals([obs(1, 2, 20), obs(2, 4, 40)], "week")) == 1


def test_old_samples_and_old_plan_are_ignored():
    assert tu.rate([obs(1, 39, 390)], "week", T0 + timedelta(days=40)) is None
    assert tu.rate([obs(1, 39, 390)], "week", T0 + timedelta(days=1), since=T0 + timedelta(hours=2)) is None


def test_reset_times_a_few_seconds_apart_are_the_same_window():
    assert tu.window_key("2026-12-25T23:59:58Z") == tu.window_key("2026-12-26T00:00:03+00:00")


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """假的家目錄、狀態資料夾、紀錄檔，和可以撥動的時鐘。"""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sid")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/work/demo")
    monkeypatch.setattr(tokenctl, "record_file", lambda: tmp_path / "token_record.md")
    clock = {"now": T0}
    monkeypatch.setattr(tokenctl, "now", lambda: clock["now"])
    base = tmp_path / ".claude" / "projects" / tu.encode("/work/demo")
    write(base / "sid.jsonl", line("before", -30), json.dumps({"type": "custom-title", "customTitle": "寫 A|B 文章"}))
    return tmp_path, base, clock


def official(percent):
    return ["--week", str(percent), "--week-reset", RESET]


def test_start_then_stop_writes_one_row(desk, capsys):
    tmp_path, base, clock = desk
    assert tokenctl.main(["start", *official(2)]) == 0
    with (base / "sid.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(line("main", 10) + "\n")
    write(base / "sid" / "subagents" / "agent-1.jsonl", line("sub", 11))
    write(base / "other.jsonl", line("other", 12))  # 同時在跑的另一個對話
    clock["now"] = T0 + timedelta(minutes=20)
    assert tokenctl.main(["stop", *official(8)]) == 0
    text = (tmp_path / "token_record.md").read_text(encoding="utf-8")
    row = text.splitlines()[-1]
    assert "demo_寫 A｜B 文章" in row and "$40.00" in row and "0.02 → 0.08" in row
    assert row.count("|") == text.splitlines()[-2].count("|")
    saved = tokenctl._read_lines(tokenctl.folder() / "records.jsonl")
    assert len(saved) == 1 and saved[0]["calls"] == 2
    # 校正用的是這台電腦全部的用量：記錄前的一次、主對話、子代理、另一個對話
    assert tokenctl.ledger().local(tu.window_start("week", RESET), clock["now"]) == pytest.approx(80)
    assert not list((tokenctl.folder() / "active").glob("*"))


def test_works_without_official_percent(desk, capsys):
    tmp_path, _, clock = desk
    tokenctl.main(["start"])
    with (desk[1] / "sid.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(line("main", 2) + "\n")
    clock["now"] = T0 + timedelta(minutes=5)
    assert tokenctl.main(["stop"]) == 0
    assert "資料不足" in (tmp_path / "token_record.md").read_text(encoding="utf-8")
    assert tokenctl.observations() == []


def test_stop_without_start_and_start_twice(desk, capsys):
    tmp_path, _, clock = desk
    assert tokenctl.main(["stop"]) == 1
    assert "/start-record-token" in capsys.readouterr().out
    tokenctl.main(["start"])
    clock["now"] = T0 + timedelta(minutes=5)
    tokenctl.main(["start"])
    assert "已經在記錄" in capsys.readouterr().out
    active = next((tokenctl.folder() / "active").glob("*.json"))
    assert json.loads(active.read_text(encoding="utf-8"))["start"] == T0.isoformat()
    assert not (tmp_path / "token_record.md").exists()


def test_a_recording_from_before_clear_can_still_be_settled(desk, capsys, monkeypatch):
    """用過 /clear 之後，同一個視窗是新的對話編號。"""
    tmp_path, base, clock = desk
    tokenctl.main(["start"])
    clock["now"] = T0 + timedelta(minutes=5)
    (base / "new.jsonl").write_text((base / "sid.jsonl").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "new")
    capsys.readouterr()
    assert tokenctl.main(["stop"]) == 1 and "--session sid" in capsys.readouterr().out
    assert tokenctl.main(["stop", "--session", "sid"]) == 0 and (tmp_path / "token_record.md").exists()
    assert tokenctl.main(["stop"]) == 1 and "--session" not in capsys.readouterr().out.split("寫入：")[-1]


def test_a_recording_whose_conversation_is_gone_does_not_stay_forever(desk, capsys):
    _, base, _ = desk
    tokenctl.main(["start"])
    (base / "sid.jsonl").unlink()
    assert tokenctl.main(["stop"]) == 1 and "已經拿掉" in capsys.readouterr().out
    tokenctl.main(["status"])
    assert "記錄中" not in capsys.readouterr().out


def test_usage_elsewhere_is_reported(desk, capsys):
    _, base, clock = desk
    write(base / "other.jsonl", line("big", -20, output=10_000_000))
    tokenctl.main(["start", *official(22)])  # 220 美元對 22%：1% 約 10 美元
    clock["now"] = T0 + timedelta(minutes=20)
    tokenctl.main(["stop", *official(42)])
    assert "來自別處" in capsys.readouterr().out


def test_worktree_belongs_to_its_project():
    from pathlib import Path

    assert Path(state.project_folder("/work/demo/.claude/worktrees/x")) == Path("/work/demo")
    assert state.project_folder("/work/demo") == "/work/demo"


def user(text, **extra):
    return json.dumps({"type": "user", "message": {"role": "user", "content": text}, **extra})


def command(name):
    return user(f"<command-message>{name}</command-message>\n<command-name>/{name}</command-name>")


def report(clock, minutes=60, period="week"):
    clock["now"] = T0 + timedelta(minutes=minutes)
    return token_report.report(tokenctl.ledger(), period, clock["now"])


def test_report_splits_sources_and_adds_up(desk):
    _, base, clock = desk
    parts = [{"type": "message", "output_tokens": 1_000_000},
             {"type": "advisor_message", "model": "claude-fable-5-2", "input_tokens": 1_000_000}]
    write(base / "sid.jsonl", user("寫文章"), line("main", 1, iterations=parts),
          command("stop-record-token"), user("skill 內容", isMeta=True), line("rec", 2), user("下一件事"), line("next", 3))
    write(base / "sid" / "subagents" / "agent-1.jsonl", line("sub", 4))
    tokenctl.add_projects(["/work/demo"])
    row = report(clock)["sessions"][0]
    got = {r["name"]: r["cost"] for r in row["detail"]["sources"]}
    assert got == {"主對話": pytest.approx(40), "子代理": pytest.approx(20), "顧問模型": pytest.approx(8),
                   "記錄 token 的 skill": pytest.approx(20)}
    for part in row["detail"].values():
        assert sum(r["cost"] for r in part) == pytest.approx(row["cost"])
    assert row["project"] == "demo" and row["tokens"] == 5_000_000


@pytest.mark.parametrize("name", ["start-record-token", "start_record_token"])  # 底線的是舊名稱，過去的紀錄還在用
def test_skill_started_by_claude_is_counted_as_recording(tmp_path, name):
    entry = json.loads(line("m", 1))
    entry["message"]["content"] = [{"type": "tool_use", "name": "Skill", "input": {"skill": name}}]
    path = write(tmp_path / "a.jsonl", user("開始算額度"), json.dumps(entry), line("n", 2), user("好"), line("o", 3))
    assert [c.recording for c in tu.parse_file(path).calls] == [True, True, False]


def test_forked_conversation_is_not_counted_twice(desk):
    _, base, clock = desk
    write(base / "sid.jsonl", line("a", 1))
    write(base / "fork.jsonl", line("a", 1), line("b", 2))
    tokenctl.add_projects(["/work/demo"])
    assert report(clock)["total"]["cost"] == pytest.approx(40)


def test_index_notices_new_content(desk):
    _, base, clock = desk
    tokenctl.add_projects(["/work/demo"])
    before = report(clock)["total"]["cost"]
    assert report(clock)["total"]["cost"] == before  # 第二次從快取讀，結果一樣
    with (base / "sid.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(line("new", 5) + "\n")
    assert report(clock)["total"]["cost"] == pytest.approx(before + 20)


def test_projects_are_counted_from_their_top_folder(desk):
    """Codebase 底下的專案不用列名單；子資料夾的對話算在專案底下，名稱開頭一樣的另一個專案分開算。"""
    tmp_path, _, clock = desk
    code, root = state.codebase_dir(), tmp_path / ".claude" / "projects"
    for name in ("meta", "meta-two", "hands-off"):
        (code / name).mkdir(parents=True)
    state.config_dir().mkdir(parents=True, exist_ok=True)
    (state.config_dir() / "off-limits.txt").write_text("hands-off\n", encoding="utf-8")
    for number, folder in enumerate((code / "meta", code / "meta" / "app", code / "meta-two", code / "hands-off", "/elsewhere/x")):
        write(root / tu.encode(str(folder)) / f"s{number}.jsonl", line(f"m{number}", number))
    assert sorted(s["project"] for s in report(clock)["sessions"]) == ["meta", "meta", "meta-two"]
    index = (tokenctl.folder() / "index.json").read_text(encoding="utf-8")
    assert "hands-off" not in index and "elsewhere" not in index


def test_recording_in_a_subfolder_stays_in_its_project(desk, monkeypatch):
    tmp_path, _, _ = desk
    inner = state.codebase_dir() / "meta" / "app"
    inner.mkdir(parents=True)
    entry = json.loads(line("m", 1))
    entry["cwd"] = str(inner)
    write(tmp_path / ".claude" / "projects" / tu.encode(str(inner)) / "sid.jsonl", json.dumps(entry))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(inner))
    assert tokenctl.main(["start"]) == 0 and tokenctl.projects() == []


def test_week_rolls_forward_after_reset(desk):
    book = token_report.Ledger([], [obs(1, 5, 0)], tokenctl.folder() / "index.json")
    assert book.week_start(tu.parse_time("2026-12-27T00:00:00Z")) == tu.parse_time(RESET)


def book_of(desk, *calls):
    """每個項目是（檔名, 幾分鐘後）；每次呼叫 20 美元。"""
    _, base, clock = desk
    for name in {c[0] for c in calls}:
        write(base / f"{name}.jsonl", *[line(f"{name}{m}", m) for n, m in calls if n == name])
    tokenctl.add_projects(["/work/demo"])
    clock["now"] = T0 + timedelta(hours=30)
    return tokenctl.ledger()


def test_five_hour_windows_follow_the_official_rule(desk):
    # 1:03 開窗（取整到 1:00）→ 6:00 重設；5:59 還在同一窗，6:01 開新窗
    book = book_of(desk, ("sid", 3), ("other", 299), ("sid", 301))
    assert book.five_starts == [T0.timestamp(), (T0 + timedelta(minutes=300)).timestamp()]


def test_report_peak_uses_the_fullest_window(desk):
    tokenctl.observe({"five": {"percent": 40, "resets_at": (T0 + timedelta(hours=5)).isoformat()}}, T0 + timedelta(minutes=40))
    book = book_of(desk, ("sid", 3), ("other", 30), ("sid", 60 * 20))
    data = token_report.report(book, "month", T0 + timedelta(hours=30))
    assert data["total"]["peak"] == pytest.approx(0.4) and data["total"]["peak_at"] == T0.timestamp()
    assert data["total"]["share"]["week"] is None  # 每週的還沒有官方數字
    peaks = {s["id"]: s["peak"] for s in data["sessions"]}
    assert peaks["other"] == pytest.approx(0.2) and 0.2 <= peaks["sid"] < 0.3  # sid 後來那個窗口沒有官方數字，用比例估


def test_a_window_never_exceeds_one_hundred_percent():
    now, samples = T0 + timedelta(hours=41), [obs(1, 39, 390)]
    assert tu.rate(samples, "week", now, fullest=500) == tu.rate(samples, "week", now)  # 本來就低於 100%
    low, high = tu.rate(samples, "week", now, fullest=2000)
    assert low == pytest.approx(20) and high > low


def test_projects_add_up_to_their_conversations_and_to_the_official_number(desk):
    tokenctl.observe({"week": {"percent": 30, "resets_at": RESET}}, T0 + timedelta(hours=2))
    tokenctl.observe({"week": {"percent": 50, "resets_at": RESET}}, T0 + timedelta(hours=20, minutes=5))
    book = book_of(desk, ("sid", 3), ("other", 30), ("sid", 60 * 20))
    data = token_report.report(book, "week", T0 + timedelta(hours=30))
    rows = {s["id"]: s["share"]["week"] for s in data["sessions"]}
    assert rows == {"sid": pytest.approx(0.35), "other": pytest.approx(0.15)}  # 30% 一人一半，後來的 20% 只有一個在用
    assert sum(rows.values()) == pytest.approx(data["total"]["share"]["week"]) == pytest.approx(0.5) and data["elsewhere"] == 0


# ---- 分配一個窗口 ----

def split(costs, readings, usual=None, **more):
    """每小時一次呼叫，第一次在 0.5。"""
    return token_share.split([i + 0.5 for i in range(len(costs))], costs, readings, 0, usual, **more)


def test_this_weeks_own_numbers_decide_not_the_past_rate():
    assert split([30, 10], [(2, 10)], usual=5).shares == [pytest.approx(7.5), pytest.approx(2.5)]


def test_growth_while_nothing_ran_here_is_elsewhere():
    found = split([10], [(0.4, 6), (1, 10)], usual=2)
    assert found.elsewhere == [(0.4, 6)] and found.shares == [pytest.approx(4)]


def test_far_too_little_use_does_not_take_the_whole_growth():
    found = split([1], [(1, 20)], usual=10)  # 平常 20% 要 200，這裡只用了 1
    assert found.shares == [pytest.approx(0.2)] and found.elsewhere == [(1, pytest.approx(19.8))]


def test_stale_numbers_from_an_idle_conversation_are_ignored():
    assert split([10, 10], [(1, 10), (1.2, 4), (2, 20)]) == split([10, 10], [(1, 10), (2, 20)])


def test_use_after_the_last_official_number_follows_this_window():
    assert split([10, 10, 5], [(2, 20)], usual=1.5).shares[2] == pytest.approx(5)


def test_the_last_few_percent_stay_within_what_the_official_number_allows():
    found = split([10, 10, 9], [(2, 20), (3, 21)])  # 照比例是 9%，但官方只說 21 到 22 之間
    assert found.shares[2] == pytest.approx(2)


def test_nothing_is_claimed_before_any_official_number():
    assert split([10], []).shares == [None] and split([10], [(1, 0)]).shares == [None]
    assert split([10], [], usual=5).shares == [pytest.approx(2)]


def test_a_used_reset_starts_over():
    found = split([10, 10], [(1, 50), (1.2, 0), (2, 10)], may_drop=True)
    assert found.shares == [pytest.approx(50), pytest.approx(10)]


# ---- 外掛收到的官方百分比 ----

def drop(moment, five=None, week=None, session="a", reset=RESET):
    folder = tokenctl.folder() / "official"
    folder.mkdir(exist_ok=True)
    limits = [{"kind": kind, "percentUsed": percent, "resetsAt": at} for kind, percent, at in (
        ("five_hour", five, (T0 + timedelta(hours=5)).isoformat()), ("seven_day", week, reset)) if percent is not None]
    ms = int((T0 + timedelta(minutes=moment)).timestamp() * 1000)
    (folder / f"{ms}-{session}.json").write_text(json.dumps({"time": ms, "limits": limits}), encoding="utf-8")


def test_official_numbers_from_the_plugin_are_kept_once(desk):
    drop(1, five=3, week=10)
    drop(2, five=3, week=10, session="b")  # 別的對話報同一組
    drop(3, five=5, week=9, session="idle")  # 每週的是舊數字
    drop(4, week=50, reset="2026-12-19T00:00:00.000Z")  # 已經重設過的窗口
    (tokenctl.folder() / "official" / "x.json").write_text("{", encoding="utf-8")  # 可能還在寫
    tokenctl.take_official()
    assert [(o.get("five", {}).get("percent"), o.get("week", {}).get("percent")) for o in tokenctl.observations()] == [(3, 10), (5, None)]
    assert [p.name for p in (tokenctl.folder() / "official").glob("*")] == ["x.json"]
    drop(5, five=5, week=10)
    tokenctl.take_official()
    assert len(tokenctl.observations()) == 2


def weeks(clock, days):
    clock["now"] = T0 + timedelta(days=days)
    changed = tokenctl.save_weeks(tokenctl.ledger())
    return changed, token_report.read_weeks(tokenctl.weeks_path())


def test_weekly_summary_survives_deleted_transcripts(desk):
    _, base, clock = desk
    features.set_enabled("token_weekly", True)
    tokenctl.add_projects(["/work/demo"])
    write(base / "sid.jsonl", line("a", 1))
    tokenctl.observe({"week": {"percent": 3, "resets_at": RESET}}, T0 + timedelta(minutes=5))
    assert weeks(clock, 1) == (0, [])  # 這一週還沒結束
    changed, saved = weeks(clock, 7)
    assert changed == 1 and saved[0]["cost"] == pytest.approx(20) and saved[0]["official"] == 3
    assert saved[0]["folders"][0]["name"] == "demo"
    (base / "sid.jsonl").unlink()
    assert weeks(clock, 8) == (0, saved)
    write(base / "sid.jsonl", line("a", 1), line("b", 2))  # 後來補算到更多，才更新
    changed, saved = weeks(clock, 9)
    assert changed == 1 and len(saved) == 1 and saved[0]["cost"] == pytest.approx(40)


def test_weekly_summary_is_off_by_default_and_never_overwrites_a_broken_file(desk):
    _, base, clock = desk
    tokenctl.add_projects(["/work/demo"])
    write(base / "sid.jsonl", line("a", 1))
    assert weeks(clock, 7) == (0, [])
    features.set_enabled("token_weekly", True)
    tokenctl.weeks_path().write_text("壞掉", encoding="utf-8")
    with pytest.raises(ValueError):
        weeks(clock, 7)
    assert tokenctl.weeks_path().read_text(encoding="utf-8") == "壞掉"


def test_files_being_replaced_are_read_again(desk, capsys, monkeypatch):
    """Windows 上剛好在換檔的那一瞬間讀不到：每次都要讀第二遍才讀得到，不能中斷，也不能當成沒有。"""
    _, base, clock = desk
    features.set_enabled("token_weekly", True)
    token_report.set_week_reset(5, "08:00", T0)
    state.write_atomic(tokenctl.folder() / "plan-changed", T0.isoformat())
    write(base / "sid.jsonl", line("a", 1))
    tokenctl.add_projects(["/work/demo"])
    _, saved = weeks(clock, 7)
    clock["now"] = T0
    real, waiting, names = Path.read_text, set(), set()

    def read(path, *args, **kwargs):
        if path.is_relative_to(tokenctl.folder()) and path not in waiting:
            waiting.add(path)
            names.add(path.name)
            raise PermissionError(13, "being replaced")
        waiting.discard(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    assert tokenctl.plan_changed_at() == T0 and tokenctl.projects() == ["/work/demo"]
    assert token_report.read_weeks(tokenctl.weeks_path()) == saved and len(saved) == 1
    assert tokenctl.main(["start", *official(2)]) == 0 and tokenctl.main(["start"]) == 0
    assert "已經在記錄了" in capsys.readouterr().out
    assert tokenctl.main(["status"]) == 0 and "記錄中：demo" in capsys.readouterr().out
    clock["now"] = T0 + timedelta(minutes=20)
    assert tokenctl.main(["stop", *official(8)]) == 0
    assert token_report._own_week_reset() != token_report.DEFAULT_WEEK_RESET
    assert {"plan-changed", "projects.txt", "weekly.json", "observations.jsonl", "index.json", "week-reset.txt", "sid.json"} <= names


def test_share_is_shown_as_a_decimal():
    assert [token_report.show(v) for v in (None, 0, 0.0004, 0.0084, 0.56, 1.934)] == [
        "資料不足", "0.00", "不到 0.001", "0.008", "0.56", "1.93"]


def test_old_weekly_summaries_with_text_ranges_are_rebuilt(desk):
    _, base, clock = desk
    features.set_enabled("token_weekly", True)
    tokenctl.add_projects(["/work/demo"])
    write(base / "sid.jsonl", line("a", 1))
    _, saved = weeks(clock, 7)
    old = {**saved[0], "share": "1～2%"}
    del old["share_max"]
    tokenctl.weeks_path().write_text(json.dumps([old]), encoding="utf-8")
    changed, saved = weeks(clock, 7)
    assert changed == 1 and "share_max" in saved[0]


def test_week_starts_when_the_user_says_without_official_data(desk):
    book = token_report.Ledger([], [], tokenctl.folder() / "index.json")
    assert book.week_start(tu.parse_time("2026-12-19T08:00:00+08:00")).astimezone().weekday() == 0  # 沒寫就從週一算
    (tokenctl.folder() / "week-reset.txt").write_text("2026-12-26T08:00:00+08:00\n", encoding="utf-8")
    saturday = tu.parse_time("2026-12-19T08:00:00+08:00")
    assert book.week_start(saturday) == saturday
    assert book.week_start(saturday - timedelta(seconds=1)) == saturday - timedelta(days=7)
    assert book.week_start(tu.parse_time("2027-01-08T12:00:00+08:00")) == tu.parse_time("2027-01-02T08:00:00+08:00")


def test_the_reset_time_can_be_filled_in(desk):
    index = tokenctl.folder() / "index.json"
    book, now = token_report.Ledger([], [], index), tu.parse_time("2026-12-23T12:00:00+08:00")
    assert token_report.week_reset(book, now) == {"weekday": 0, "time": "00:00", "source": "unknown"}
    token_report.set_week_reset(5, "08:00", now)
    assert token_report.week_reset(book, now) == {"weekday": 5, "time": "08:00", "source": "own"}
    for weekday, clock in ((7, "08:00"), (5, "8 點")):
        with pytest.raises(ValueError):
            token_report.set_week_reset(weekday, clock, now)
    official = token_report.Ledger([], [{"time": "2026-12-22T00:00:00Z", "week": {"percent": 1, "resets_at": RESET}}], index)
    assert token_report.week_reset(official, now)["source"] == "official"


def test_promotion_counts_half_toward_the_limit_only(tmp_path):
    before, during, after = ("2026-12-21T18:59:59Z", "2026-12-21T19:00:00Z", "2027-01-04T00:00:00Z")
    lines = []
    for i, moment in enumerate((before, during, after)):
        entry = json.loads(line(f"m{i}", 0))
        entry["timestamp"] = moment
        lines.append(json.dumps(entry))
    calls = tu.parse_file(write(tmp_path / "a.jsonl", *lines)).calls
    assert [c.usage.cost for c in calls] == [pytest.approx(20)] * 3
    assert [c.usage.counted for c in calls] == [pytest.approx(20), pytest.approx(10), pytest.approx(20)]


def test_percent_dropping_after_a_free_reset_starts_over():
    found = tu.intervals([obs(1, 50, 500), obs(2, 0, 510), obs(3, 10, 610)], "week")
    assert [(i.delta, i.local) for i in found] == [(50, 500), (10, 100)]
    assert tu.may_have_reset(tu.parse_time("2026-12-19T00:00:00Z"), tu.parse_time(RESET))
    assert not tu.may_have_reset(tu.parse_time("2026-12-12T00:00:00Z"), tu.parse_time("2026-12-19T00:00:00Z"))


def test_moved_reset_time_does_not_save_the_same_days_twice(desk):
    """官方重設時間變了（換方案、用掉免費重設）之後重算，過去幾週不能換個界線再存一份。"""
    _, base, clock = desk
    features.set_enabled("token_weekly", True)
    tokenctl.add_projects(["/work/demo"])
    write(base / "sid.jsonl", *(line(f"m{d}", d * 1440 + 1) for d in range(-20, 14)))
    weeks(clock, 7)
    moved = (tu.parse_time(RESET) + timedelta(days=2)).isoformat()
    tokenctl.observe({"week": {"percent": 3, "resets_at": moved}}, T0 + timedelta(days=5))
    _, saved = weeks(clock, 9)
    periods = sorted((tu.parse_time(w["start"]), tu.parse_time(w["end"])) for w in saved)
    assert all(a[1] <= b[0] for a, b in zip(periods, periods[1:])), periods
    assert periods[-1][1] == tu.parse_time(moved)  # 界線移動後多出來的那幾天仍然有存
    assert weeks(clock, 9) == (0, saved)
