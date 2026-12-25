"""assert 自检：python test_pet.py"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import pet  # noqa: E402
import pet_hook  # noqa: E402

PY = sys.executable

WEATHER_SAMPLE = {
    "province": "海南省", "city": "海口市", "district": "龙华区",
    "weather": "小雨", "weather_icon": "305", "temperature": 14.7,
    "feels_like": 15, "humidity": 95, "wind_direction": "西北风",
    "wind_power": "微风", "report_time": "2026-12-25 15:10:00",
}


def test_read_new_events():
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "ev.jsonl"
        evs, off = pet.read_new_events(f, 0)
        assert evs == [] and off == 0, "不存在的文件应返回空"

        f.write_text('{"event":"Stop","ts":1,"sid":"sa","name":"alpha"}\n'
                     '{"event":"UserPromptSubmit","ts":2}\n', encoding="utf-8")
        evs, off = pet.read_new_events(f, 0)
        assert evs == [("Stop", "sa", "alpha"), ("UserPromptSubmit", "", None)], evs
        assert off == f.stat().st_size

        # 半行不读，等补全后一次读
        with open(f, "a", encoding="utf-8") as fh:
            fh.write('{"event":"Perm')
        evs, off2 = pet.read_new_events(f, off)
        assert evs == [] and off2 == off, "不完整尾行不应产出事件"
        with open(f, "a", encoding="utf-8") as fh:
            fh.write('issionRequest","ts":3}\n垃圾行\n')
        evs, off3 = pet.read_new_events(f, off2)
        assert evs == [("PermissionRequest", "", None)], evs  # 垃圾行被跳过

        # 文件被清空（轮转）：offset 回退后重新读
        f.write_text('{"event":"Stop","ts":9}\n', encoding="utf-8")
        evs, off4 = pet.read_new_events(f, off3)
        assert evs == [("Stop", "", None)] and off4 == f.stat().st_size, "轮转后应从头读"
    print("ok read_new_events: 完整行/半行/垃圾行/轮转/sid透传")


def test_event_map_states():
    for ev, state in pet.EVENT_MAP.items():
        assert state in ("greet", "working", "attention", "oops", "done"), ev
    print("ok EVENT_MAP: 事件全部映射到合法状态")


def test_hooks_contract():
    """hooks/hooks.json 是钩子的唯一注册处：事件要覆盖 EVENT_MAP，命令要指向 pet_hook.py。"""
    hooks = json.loads((HERE / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert set(hooks) == set(pet.EVENT_MAP), f"hooks.json 事件与 EVENT_MAP 不一致: {sorted(hooks)}"
    for ev, groups in hooks.items():
        cmds = [h["command"] for g in groups for h in g["hooks"]]
        assert len(cmds) == 1, f"{ev} 应只注册一个钩子"
        cmd = cmds[0]
        assert "${CLAUDE_PLUGIN_ROOT}/pet_hook.py" in cmd, cmd
        if ev == "SessionStart":
            assert "--ensure-running" in cmd, cmd
        else:
            assert f"--event {ev}" in cmd and '--sid "${CLAUDE_SESSION_ID}"' in cmd, cmd
    # 钩子只在这里注册：不再保留往全局配置写钩子的旧安装命令
    assert not hasattr(pet, "merge_hooks") and not hasattr(pet, "remove_hooks"), \
        "旧的 --install/--uninstall 应已删除"
    print("ok hooks_contract: 事件齐全 / 命令指向 pet_hook.py / 会话 id 模板正确")


def test_session_states():
    now = 1000.0
    nss = pet.session_next_state
    assert nss("working", now - pet.WORKING_TIMEOUT - 1, now, now) == "idle", "working 超时判死"
    assert nss("working", now - 1, now, now) == "working"
    assert nss("attention", now, now - pet.ATTENTION_TTL - 1, now) == "idle", "审阅超时视为已处理"
    assert nss("oops", now, now - pet.TEMP_STATE_SECONDS - 1, now) == "working", "工具失败闪完继续干"
    assert nss("done", now, now - pet.TEMP_STATE_SECONDS - 1, now) == "idle"
    assert nss("greet", now, now - pet.TEMP_STATE_SECONDS - 1, now) == "idle"
    # 聚合优先级：attention > working > oops > done > greet > idle
    agg = pet.aggregate_state
    assert agg({}) == "idle"
    assert agg({"a": {"state": "working"}, "b": {"state": "done"}}) == "working", "还有人干就 working"
    assert agg({"a": {"state": "attention"}, "b": {"state": "working"}}) == "attention"
    assert agg({"a": {"state": "done"}}) == "done"
    print("ok session_states: 单会话流转 + 多会话聚合优先级")


def test_hook_subprocess(tmp_home):
    """真实跑一遍 pet_hook.py（HOME 指向临时目录），验证落盘内容。"""
    # 去掉会话注入的项目目录变量：本用例要验证的是"回退到 cwd"
    env = {k: v for k, v in os.environ.items()
           if k not in ("ZCODE_PROJECT_DIR", "CLAUDE_PROJECT_DIR")}
    env["USERPROFILE"] = str(tmp_home)
    d = tempfile.mkdtemp()
    r = subprocess.run([PY, str(HERE / "pet_hook.py"), "--event", "Stop", "--sid", "sess1"],
                       capture_output=True, env=env, cwd=d, timeout=10)
    assert r.returncode == 0, r.stderr
    # 无 --sid 时回退环境变量
    r2 = subprocess.run([PY, str(HERE / "pet_hook.py"), "--event", "Stop"],
                        capture_output=True, env={**env, "CLAUDE_SESSION_ID": "fromenv"},
                        cwd=d, timeout=10)
    assert r2.returncode == 0, r2.stderr
    f = tmp_home / ".zcode" / "pet" / "events.jsonl"
    lines = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["event"] == "Stop" and lines[0]["ts"] > 0
    assert lines[0]["sid"] == "sess1"
    assert lines[0]["name"] == Path(d).name, "任务名应取项目目录名"
    assert lines[1]["sid"] == "fromenv", "无 --sid 应回退环境变量"
    print("ok pet_hook: 子进程写入 sid/name（--sid 与环境变量双通道）")


def test_ensure_running(tmp_home):
    """--ensure-running：心跳新鲜不重复拉起；过期或缺失则先写心跳再分离启动 pythonw。"""
    import pet_hook as _hook
    saved = (_hook.PET_DIR, _hook.EVENTS_FILE, _hook.HEARTBEAT, sys.executable)
    _hook.PET_DIR = tmp_home / ".zcode" / "pet"
    _hook.EVENTS_FILE = _hook.PET_DIR / "events.jsonl"
    _hook.HEARTBEAT = _hook.PET_DIR / "heartbeat"
    spawned = []

    class FakePopen:  # 不真的起进程，只记参数
        def __init__(self, args, **kw):
            spawned.append((args, kw))

    real_popen = _hook.subprocess.Popen
    _hook.subprocess.Popen = FakePopen
    try:
        # 没有心跳 → 拉起，且启动前先写心跳（防并发重复拉起）
        assert _hook.ensure_running() is True
        assert len(spawned) == 1
        assert _hook.HEARTBEAT.exists(), "启动前应先写心跳"
        args, kw = spawned[0]
        assert args[0].lower().endswith("pythonw.exe"), args
        assert args[1].endswith("pet.py"), args
        assert kw["cwd"] == str(_hook.PET_DIR)
        assert kw["creationflags"] == (_hook.subprocess.DETACHED_PROCESS
                                       | _hook.subprocess.CREATE_NEW_PROCESS_GROUP)
        # 心跳新鲜 → 不再拉起
        assert _hook.ensure_running() is False
        assert len(spawned) == 1
        # 心跳过期 → 再拉起
        old = time.time() - _hook.HEARTBEAT_STALE - 1
        os.utime(_hook.HEARTBEAT, (old, old))
        assert _hook.ensure_running() is True
        assert len(spawned) == 2
        # 同目录没有 pythonw.exe → 退回当前解释器
        os.utime(_hook.HEARTBEAT, (old, old))
        sys.executable = str(tmp_home / "nowhere" / "python.exe")
        assert _hook.ensure_running() is True
        assert spawned[2][0][0] == sys.executable, spawned[2][0]
    finally:
        sys.executable = saved[3]
        _hook.subprocess.Popen = real_popen
        _hook.PET_DIR, _hook.EVENTS_FILE, _hook.HEARTBEAT = saved[:3]
    print("ok ensure_running: 心跳新鲜不重复 / 先写心跳再启动 / 分离启动 pythonw / 无 pythonw 回退")


def test_interactions():
    """实例化真实 Pet，模拟鼠标事件序列验证 拖拽/单击撸猫/睡觉唤醒。"""
    import pet as _pet
    try:
        p = _pet.Pet()
    except Exception as e:  # 无显示环境时跳过
        print(f"skip interactions: {e}")
        return

    class E:  # 模拟 tkinter 事件对象（x/y=窗口客户区坐标，x_root/y_root=屏幕坐标）
        def __init__(self, x, y, x_root, y_root):
            self.x, self.y, self.x_root, self.y_root = x, y, x_root, y_root

    p.root.update_idletasks()
    gx0, gy0 = p.root.winfo_x(), p.root.winfo_y()

    # 单击（屏幕位移低于阈值）→ 撸猫反应
    p.state, p.state_ts = "sleep", time.time()
    p._press(E(88, 150, 1000, 800)); p._drag_move(E(90, 152, 1002, 802)); p._release(E(90, 152, 1002, 802))
    assert p.state == "idle", "单击应把睡猫唤醒"
    assert p.pat_until > time.time(), "单击应有撸猫反应"

    # 拖拽（屏幕位移 +62,+50）→ 窗口位移，且不算撸猫
    p.pat_until = 0
    p._press(E(88, 150, 1000, 800))
    p._drag_move(E(138, 190, 1050, 830)); p._drag_move(E(150, 200, 1062, 850))
    p._release(E(150, 200, 1062, 850))
    p.root.update()  # geometry() 异步生效，等窗口管理器应用
    assert p.root.winfo_x() == gx0 + 62 and p.root.winfo_y() == gy0 + 50
    assert p.pat_until == 0, "拖拽不应触发撸猫"

    # 防抽搐回归：窗口移动后 Windows 补发"假 MOUSEMOVE"（指针屏幕位置没变）
    # → 窗口必须原地不动，否则就是来回抽搐的老 bug
    p._press(E(88, 150, 2000, 900))
    p._drag_move(E(138, 190, 2050, 930))
    p.root.update()
    x_moved = p.root.winfo_x()
    p._drag_move(E(88, 140, 2050, 930))  # 假事件：客户区坐标变了但屏幕坐标没变
    p.root.update()
    assert p.root.winfo_x() == x_moved, "静止指针的假事件不应挪动窗口（抽搐回归）"
    p._release(E(88, 140, 2050, 930))

    # 事件驱动流转：on_event("Stop") → done + 气泡
    p.muted = True
    p.on_event("Stop")
    assert p.state == "done" and p.bubble_text == "✅ 任务完成！"

    p.root.destroy()
    print("ok interactions: 单击撸猫/拖拽移动/睡觉唤醒/on_event 流转")


def test_weather_card_layout(tmp_root):
    """卡片布局：窗口向上加高、底边不动；缩放同步；气泡在卡片下方；保存位置不含卡片；收起还原。"""
    import pet as _pet
    saved_paths = (_pet.HEARTBEAT, _pet.EVENTS_FILE)
    _pet.HEARTBEAT = tmp_root / "heartbeat"
    _pet.EVENTS_FILE = tmp_root / "events.jsonl"
    try:
        p = _pet.Pet()
    except Exception as e:
        _pet.HEARTBEAT, _pet.EVENTS_FILE = saved_paths
        print(f"skip weather_card_layout: {e}")
        return
    try:
        p._set_scale(1.0)
        p.root.update()
        x0, y0 = p.root.winfo_x(), p.root.winfo_y()
        assert p.H == 250 and p.CARD == 0
        view = _pet.weather_view(_pet.parse_weather(WEATHER_SAMPLE))
        p._show_card(view, _pet.CARD_SECONDS)
        p.root.update()
        assert p.CARD == _pet.CARD_H == 122
        assert p.H == 250 + _pet.CARD_H and p.root.winfo_height() == p.H
        assert p.cv.winfo_height() == p.H, "画布应随卡片一起加高，否则只剩头部可见"
        assert p.cv.winfo_width() == p.W
        assert p.root.winfo_y() == y0 - _pet.CARD_H, "窗口应向上加高"
        assert p.root.winfo_y() + p.root.winfo_height() == y0 + 250, "底边不动"
        assert p.root.winfo_x() == x0

        bottom = p.root.winfo_y() + p.root.winfo_height()
        p._set_scale(1.5)
        p.root.update()
        assert p.CARD == round(_pet.CARD_H * 1.5) == 183
        assert p.H == round(250 * 1.5) + 183
        assert p.root.winfo_height() == p.H
        assert p.cv.winfo_width() == p.W and p.cv.winfo_height() == p.H, "缩放时画布也要同步"
        assert p.root.winfo_y() + p.root.winfo_height() == bottom, "缩放时底边不动"
        p._set_scale(1.0)
        p.root.update()

        p.say("提醒", 5)
        p.draw()
        p.root.update()
        polys = [i for i in p._bubble_ids if p.cv.type(i) == "polygon"]
        assert len(polys) == 2, polys
        card_ys = p.cv.coords(polys[0])[1::2]
        bubble_ys = p.cv.coords(polys[1])[1::2]
        assert min(bubble_ys) >= 4 + p.CARD, (min(bubble_ys), p.CARD)
        assert max(card_ys) <= 4 + p.CARD + 8, "卡片在气泡上方"

        p.root.geometry("+300+300")
        p.root.update()
        p._save()
        assert _pet.load_settings()["y"] == 300 + p.CARD, "保存的是宠物本体位置"
        assert _pet.load_settings()["x"] == 300

        p._hide_card()
        p.root.update()
        assert p.card is None and p.CARD == 0 and p.H == 250
        assert p.root.winfo_height() == 250
        assert p.root.winfo_y() == 300 + _pet.CARD_H

        # 收起后立刻再显示（中间不跑事件循环）：窗口位置不应漂移
        p._show_card(view, _pet.CARD_SECONDS)
        p.root.update()
        y_card = p.root.winfo_y()
        p._hide_card()
        p._show_card(view, _pet.CARD_SECONDS)
        p.root.update()
        assert p.root.winfo_y() == y_card, "连续收起/显示卡片窗口不应漂移"
    finally:
        p._set_scale(1.0)
        p.root.destroy()
        _pet.HEARTBEAT, _pet.EVENTS_FILE = saved_paths
    print("ok weather_card_layout: 加高/底边不动/缩放/气泡位置/保存位置/收起还原")


def test_weather_menu():
    """右键菜单：「查询天气」位于「巡逻」之后，绑定 show_weather。"""
    import pet as _pet
    try:
        p = _pet.Pet()
    except Exception as e:
        print(f"skip weather_menu: {e}")
        return
    items = []

    class FakeMenu:
        def __init__(self, *a, **kw):
            pass

        def add_command(self, **kw):
            items.append(("command", kw["label"], kw.get("command")))

        def add_checkbutton(self, **kw):
            items.append(("check", kw["label"], None))

        def add_radiobutton(self, **kw):
            items.append(("radio", kw["label"], None))

        def add_separator(self):
            items.append(("sep", "", None))

        def add_cascade(self, **kw):
            items.append(("cascade", kw["label"], None))

        def tk_popup(self, *a):
            pass

    class E:
        x_root = y_root = 0

    real_menu = _pet.tk.Menu
    _pet.tk.Menu = FakeMenu
    try:
        p._popup(E())
        labels = [label for _, label, _ in items]
        assert "查询天气" in labels, labels
        assert labels.index("查询天气") > labels.index("巡逻"), labels
        cmd = next(c for _, label, c in items if label == "查询天气")
        assert cmd == p.show_weather, "菜单项应绑定 show_weather"
    finally:
        _pet.tk.Menu = real_menu
        p.root.destroy()
    print("ok weather_menu: 「查询天气」在「巡逻」之后并绑定 show_weather")


def test_delete_skin_menu(tmp_root):
    """删除形象子菜单：没有用户皮肤时不显示；有用户皮肤时显示对应条目。"""
    import pet as _pet
    saved = (_pet.PETS_DIR, _pet.CURRENT_FILE)
    _pet.PETS_DIR = tmp_root / "pets"
    _pet.PETS_DIR.mkdir(parents=True)
    _pet.CURRENT_FILE = tmp_root / "current.txt"
    try:
        try:
            p = _pet.Pet()
        except Exception as e:
            _pet.PETS_DIR, _pet.CURRENT_FILE = saved
            print(f"skip delete_skin_menu: {e}")
            return
        cascades = []

        class FakeMenu:
            def __init__(self, *a, **kw):
                pass

            def add_command(self, **kw):
                pass

            def add_checkbutton(self, **kw):
                pass

            def add_radiobutton(self, **kw):
                pass

            def add_separator(self):
                pass

            def add_cascade(self, **kw):
                cascades.append(kw["label"])

            def tk_popup(self, *a):
                pass

        class E:
            x_root = y_root = 0

        real_menu = _pet.tk.Menu
        _pet.tk.Menu = FakeMenu
        try:
            p._popup(E())
            assert "删除形象" not in cascades, "没有用户皮肤时不应显示删除形象"
            cascades.clear()
            skin = _pet.PETS_DIR / "mypet"
            skin.mkdir()
            (skin / "meta.json").write_text(
                '{"id":"mypet","version":1,"anims":{"idle":[0,1]}}', encoding="utf-8")
            p._popup(E())
            assert "删除形象" in cascades, "有用户皮肤时应显示删除形象"
        finally:
            _pet.tk.Menu = real_menu
            p.root.destroy()
    finally:
        _pet.PETS_DIR, _pet.CURRENT_FILE = saved
    print("ok delete_skin_menu: 空用户目录隐藏 / 有用户皮肤显示")


def test_weather_flow(tmp_root):
    """查询流程：忙碌忽略重复 / 结果经 poll 落地 / 失败卡 / 12 秒到期 / 缓存命中不再取数。"""
    import pet as _pet
    saved = (_pet.HEARTBEAT, _pet.EVENTS_FILE, _pet.weather_fetch)
    _pet.HEARTBEAT = tmp_root / "heartbeat"
    _pet.EVENTS_FILE = tmp_root / "events.jsonl"
    try:
        p = _pet.Pet()
    except Exception as e:
        _pet.HEARTBEAT, _pet.EVENTS_FILE, _pet.weather_fetch = saved
        print(f"skip weather_flow: {e}")
        return
    try:
        p._set_scale(1.0)
        p.root.update()
        started, gate = threading.Event(), threading.Event()
        calls = []
        snap = _pet.parse_weather(WEATHER_SAMPLE)

        def fake_fetch(timeout=8):
            calls.append(timeout)
            started.set()
            gate.wait(2)
            return snap

        _pet.weather_fetch = fake_fetch
        p.show_weather()
        p.root.update()
        assert started.wait(2), "后台线程应开始取数"
        assert p._weather_busy is True
        assert p.card == _pet.weather_empty_view("正在查询…"), p.card
        assert p.card_until is None, "查询中卡片应保持"
        p.show_weather()
        assert len(calls) == 1, "进行中再次点击不应发起第二个请求"
        gate.set()
        deadline = time.time() + 2
        while p._weather_busy and time.time() < deadline:
            p.root.update()
            p.poll()
            time.sleep(0.01)
        assert p._weather_busy is False, "结果应经 poll 落地"
        assert p.card and p.card["title"] == "海南省海口市", p.card
        assert p.card["rows"][2]["value"] == "15.5 km/h"
        assert p.card_until and p.card_until > time.time()
        assert p.CARD == _pet.CARD_H

        # 缓存命中：不再取数，重新计 12 秒
        p._hide_card()
        p.root.update()
        _pet.weather_fetch = lambda timeout=8: (_ for _ in ()).throw(
            AssertionError("缓存命中不应取数"))
        p.show_weather()
        assert len(calls) == 1, "缓存命中不应发起请求"
        assert p.card and p.card["title"] == "海南省海口市"
        assert p.card_until and p.card_until > time.time()

        # 缓存过期：重新取数
        p._hide_card()
        p._weather_cache = (snap, time.time() - _pet.WEATHER_TTL - 1)
        _pet.weather_fetch = fake_fetch
        p.show_weather()
        deadline = time.time() + 2
        while p._weather_busy and time.time() < deadline:
            p.root.update()
            p.poll()
            time.sleep(0.01)
        assert len(calls) == 2, "缓存过期应重新取数"
        assert p.card and p.card["title"] == "海南省海口市"

        # 失败：显示暂时查不到天气 12 秒，不缓存
        p._hide_card()
        p._weather_cache = None
        _pet.weather_fetch = lambda timeout=8: None
        p.show_weather()
        deadline = time.time() + 2
        while p._weather_busy and time.time() < deadline:
            p.root.update()
            p.poll()
            time.sleep(0.01)
        assert p.card == _pet.weather_empty_view("暂时查不到天气"), p.card
        assert p._weather_cache is None, "失败不应缓存"
        assert p.card_until and p.card_until > time.time()

        # 到期后 tick 收起卡片
        p.card_until = time.time() - 0.01
        p.tick()
        p.root.update()
        assert p.card is None and p.CARD == 0, "到期后 tick 应收起卡片"
        assert p.H == 250
        assert p.cv.winfo_height() == 250, "卡片收起后画布应还原高度"
    finally:
        p._set_scale(1.0)
        p.root.destroy()
        _pet.HEARTBEAT, _pet.EVENTS_FILE, _pet.weather_fetch = saved
    print("ok weather_flow: 忙碌忽略 / poll 落地 / 失败卡 / 到期收起 / 缓存与过期")


def test_done_sound(tmp_root):
    """收工提示音：皮肤有 done.mp3 播语音；没有或播不出来退回系统提示音；静音都不响。"""
    import pet as _pet
    saved = (_pet.PETS_DIR, _pet.BUNDLED_PETS_DIR, _pet.CURRENT_FILE, _pet.play_file)
    _pet.BUNDLED_PETS_DIR = tmp_root / "none"
    _pet.CURRENT_FILE = tmp_root / "current.txt"
    _pet.PETS_DIR = tmp_root / "pets"
    for pid in ("withvoice", "novoice"):
        (_pet.PETS_DIR / pid).mkdir(parents=True)
        (_pet.PETS_DIR / pid / "meta.json").write_text(
            json.dumps({"id": pid, "version": 1, "anims": {"idle": [0, 1]}}), encoding="utf-8")
    (_pet.PETS_DIR / "withvoice" / "done.mp3").write_bytes(b"")
    calls = []
    _pet.play_file = lambda path: calls.append(("play_file", path)) or True
    try:
        p = _pet.Pet(pet_id="withvoice")
        p.beep = lambda kind: calls.append(("beep", kind))
        p.on_event("Stop")
        assert calls == [("play_file", str(_pet.PETS_DIR / "withvoice" / "done.mp3"))], calls
        p.root.destroy()

        p = _pet.Pet(pet_id="novoice")
        p.beep = lambda kind: calls.append(("beep", kind))
        p.on_event("Stop")
        assert calls[-1] == ("beep", "asterisk"), calls
        # 播放失败 → 退回系统提示音
        _pet.play_file = lambda path: False
        p.pid = "withvoice"
        p.on_event("Stop")
        assert calls[-1] == ("beep", "asterisk"), calls
        # 静音 → 都不响
        p.muted = True
        n = len(calls)
        p.on_event("Stop")
        assert len(calls) == n, calls
        p.root.destroy()
    finally:
        _pet.PETS_DIR, _pet.BUNDLED_PETS_DIR, _pet.CURRENT_FILE, _pet.play_file = saved
    print("ok done_sound: 有语音播语音 / 无语音与播放失败退回提示音 / 静音不响")


def test_codex_pet_support():
    # URL / id 解析
    assert pet.pet_id_from("non0") == "non0"
    assert pet.pet_id_from("https://codex-pets.net/#/pets/non0") == "non0"

    # 状态映射的动画必须在 v1 图集定义里（v1 是 v2 子集，向下兼容两种图集）
    v1_ids = {a for a, _, _ in pet.ANIMS_V1}
    for state, (anim, speed) in pet.STATE_ANIM.items():
        assert anim in v1_ids, f"{state} 映射到不存在的动画 {anim}"
        assert 0 < speed <= 2

    # 图集规格自洽：行号/帧数不越界
    assert max(r for _, r, _ in pet.ANIMS_V1) == 8          # 9 行
    assert max(r for _, r, _ in pet.ANIMS_V2) == 10         # 11 行
    assert all(n <= pet.COLS for _, _, n in pet.ANIMS_V2)   # 每行 ≤ 8 帧

    # 已下载宠物（non0）资产完整性：meta 里的每个动画每一帧都存在
    mfile = pet.PETS_DIR / "non0" / "meta.json"
    if not mfile.exists():
        print("skip codex 资产检查: 未下载 non0")
        return
    meta = json.loads(mfile.read_text(encoding="utf-8"))
    assert meta["version"] == 2
    fdir = pet.PETS_DIR / "non0" / "frames"
    for anim, (_, n) in meta["anims"].items():
        for i in range(n):
            assert (fdir / f"{anim}_{i}.png").exists(), f"缺帧 {anim}_{i}"
    print(f"ok codex-pets: 映射/规格自洽/资产完整({sum(n for _, n in meta['anims'].values())} 帧)")


def test_weather_helpers():
    """天气纯函数：风级换算、数值格式、图标表。"""
    wk = pet.wind_kph
    assert wk("微风") == 15.5, "风名应取对应风级中值"
    assert wk("6-7") == 50.0, "区间取两级中值平均"
    assert wk("4~5") == 29.5 and wk("4至5") == 29.5, "~ / 至 也算区间"
    assert wk("3级") == 15.5 and wk("Level 3") == 15.5 and wk("2") == 8.5, "单级取中值"
    assert wk("") == 0 and wk(None) == 0 and wk("乱写") == 0, "认不出返回 0"
    assert wk("15级") == 118, "越界级别夹取到 12 级"

    nt = pet.num_text
    assert nt(14.7) == "14.7" and nt(15.0) == "15" and nt(15.5) == "15.5"

    g = pet.weather_glyph
    assert g("100") == "☀" and g("101") == "⛅" and g("104") == "☁"
    assert g("302") == "⛈" and g("305") == "☔" and g("399") == "☔"
    assert g("400") == "❄" and g("501") == "≋"
    assert g("999") == "" and g(None) == "" and g("abc") == ""
    print("ok weather_helpers: 风级/数值/图标")


def test_parse_weather():
    """parse_weather：实测响应折成快照；数字字符串可解析；缺必填字段/非对象返回 None。"""
    snap = pet.parse_weather(WEATHER_SAMPLE)
    assert snap == {
        "region": "海南省", "city": "海口市", "summary": "小雨",
        "temp": 14.7, "feels": 15.0, "humidity": 95.0,
        "wind_kph": 15.5, "icon": "305",
    }, snap
    snap2 = pet.parse_weather({**WEATHER_SAMPLE, "temperature": "14.7",
                               "humidity": "95", "feels_like": "15"})
    assert snap2["temp"] == 14.7 and snap2["humidity"] == 95.0 and snap2["feels"] == 15.0
    snap3 = pet.parse_weather({k: v for k, v in WEATHER_SAMPLE.items()
                               if k not in ("province", "feels_like", "wind_power",
                                            "weather_icon")})
    assert snap3["region"] == "" and snap3["feels"] == 14.7 and snap3["wind_kph"] == 0
    assert snap3["icon"] == ""
    for key in ("city", "weather", "temperature", "humidity"):
        bad = dict(WEATHER_SAMPLE)
        bad.pop(key)
        assert pet.parse_weather(bad) is None, f"缺 {key} 应返回 None"
    assert pet.parse_weather({**WEATHER_SAMPLE, "city": "  "}) is None
    assert pet.parse_weather({**WEATHER_SAMPLE, "weather": ""}) is None
    assert pet.parse_weather({**WEATHER_SAMPLE, "temperature": "abc"}) is None
    assert pet.parse_weather({**WEATHER_SAMPLE, "humidity": None}) is None
    assert pet.parse_weather([1, 2]) is None and pet.parse_weather(None) is None
    print("ok parse_weather: 快照字段 / 数字字符串 / 必需字段缺失 / 非对象")


def test_weather_fetch():
    """weather_fetch：请求 UApiPro（extended=true，超时 8）；异常/非 JSON/非对象一律 None。"""
    import pet as _pet
    calls = []

    def fake_ok(url, proxy=None, timeout=30):
        calls.append((url, timeout))
        return json.dumps(WEATHER_SAMPLE, ensure_ascii=False).encode("utf-8")

    def boom(url, proxy=None, timeout=30):
        raise OSError("断开")

    def bad_json(url, proxy=None, timeout=30):
        return b"not json"

    def not_object(url, proxy=None, timeout=30):
        return b"[1, 2]"

    def run(fn):
        saved = _pet._http_get
        _pet._http_get = fn
        try:
            return _pet.weather_fetch()
        finally:
            _pet._http_get = saved

    snap = run(fake_ok)
    assert snap and snap["city"] == "海口市" and snap["summary"] == "小雨", snap
    assert calls == [(_pet.WEATHER_URL, 8)], calls
    assert "extended=true" in _pet.WEATHER_URL
    assert run(boom) is None and run(bad_json) is None and run(not_object) is None
    print("ok weather_fetch: 请求地址与超时 / 网络与响应异常返回 None")


def test_weather_view():
    """weather_view：标题拼接与去重、三行键值、图标表、空视图；不再有观测时刻脚注。"""
    snap = pet.parse_weather(WEATHER_SAMPLE)
    v = pet.weather_view(snap)
    assert v["title"] == "海南省海口市"
    assert v["icon"] == "☔" and v["temperature"] == "14.7°C" and v["summary"] == "小雨"
    assert v["rows"] == [
        {"label": "体感", "value": "15°C"},
        {"label": "湿度", "value": "95%"},
        {"label": "风速", "value": "15.5 km/h"},
    ], v["rows"]
    assert "footer" not in v, "卡片不再显示观测时刻脚注"

    def title(region, city):
        return pet.weather_view({**snap, "region": region, "city": city})["title"]

    assert title("海南省", "海口市") == "海南省海口市"
    assert title("上海市", "上海") == "上海市", "包含关系取较长的一段"
    assert title("北京市", "北京市") == "北京市"
    assert title("", "海口市") == "海口市" and title("海南省", "") == "海南省"
    assert title("", "") == "天气"

    def icon(code):
        return pet.weather_view({**snap, "icon": code})["icon"]

    assert icon("100") == "☀" and icon("101") == "⛅" and icon("104") == "☁"
    assert icon("300") == "⛈" and icon("305") == "☔" and icon("399") == "☔"
    assert icon("400") == "❄" and icon("499") == "❄" and icon("500") == "≋"
    assert icon("999") == "" and icon("") == ""
    assert pet.weather_empty_view("暂时查不到天气") == {"title": "天气", "empty": "暂时查不到天气"}
    print("ok weather_view: 标题/三行/图标表/空视图")


def test_import_pet(tmp_root):
    """--import：按图高判定 v1/v2，切成逐帧 PNG + meta.json 并设为当前；尺寸不足不落盘。"""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        print("skip import_pet: 未安装 Pillow")
        return
    import pet as _pet
    saved = (_pet.PETS_DIR, _pet.CURRENT_FILE)
    _pet.PETS_DIR = tmp_root / "pets"
    _pet.CURRENT_FILE = tmp_root / "current.txt"

    def sheet(rows):  # 合成图集：每格左上角填一个不透明色块
        im = Image.new("RGBA", (_pet.COLS * _pet.CELL_W, rows * _pet.CELL_H), (0, 0, 0, 0))
        dr = ImageDraw.Draw(im)
        for r in range(rows):
            for c in range(_pet.COLS):
                x, y = c * _pet.CELL_W, r * _pet.CELL_H
                dr.rectangle([x, y, x + 7, y + 7], fill=(r, c, 0, 255))
        return im

    try:
        src = tmp_root / "kun.png"
        sheet(9).save(src)
        pdir = _pet.import_pet(str(src), "kun", "坤坤")
        assert pdir == _pet.PETS_DIR / "kun"
        meta = json.loads((pdir / "meta.json").read_text(encoding="utf-8"))
        assert meta["id"] == "kun" and meta["name"] == "坤坤" and meta["version"] == 1
        assert meta["anims"] == {a: [row, n] for a, row, n in _pet.ANIMS_V1}
        frames = sorted((pdir / "frames").glob("*.png"))
        assert len(frames) == sum(n for _, _, n in _pet.ANIMS_V1) == 57
        with Image.open(frames[0]) as f:
            assert f.size == (_pet.CELL_W, _pet.CELL_H) and f.getpixel((0, 0))[3] == 255
        assert _pet.current_pet() == "kun", "导入后应设为当前形象"
        # 11 行图集 → v2
        src2 = tmp_root / "v2.png"
        sheet(11).save(src2)
        pdir2 = _pet.import_pet(str(src2), "v2pet", "V2")
        assert len(list((pdir2 / "frames").glob("*.png"))) == sum(n for _, _, n in _pet.ANIMS_V2) == 74
        assert json.loads((pdir2 / "meta.json").read_text(encoding="utf-8"))["version"] == 2
        # 尺寸不足 → 报错，且什么都不写
        small = tmp_root / "small.png"
        im = sheet(9).crop((0, 0, (_pet.COLS - 1) * _pet.CELL_W, 9 * _pet.CELL_H))
        im.save(small)
        try:
            _pet.import_pet(str(small), "small", "小")
            assert False, "尺寸不足应报错"
        except SystemExit as e:
            assert "尺寸不符" in str(e)
        assert not (_pet.PETS_DIR / "small").exists()
    finally:
        _pet.PETS_DIR, _pet.CURRENT_FILE = saved
    print("ok import_pet: v1 57 帧 / v2 74 帧 / 设为当前 / 尺寸不足不落盘")


def test_scaling():
    import pet as _pet
    try:
        p = _pet.Pet()
    except Exception as e:
        print(f"skip scaling: {e}")
        return
    try:
        # 档位 -> 整数分数映射（tk zoom/subsample 组合）
        assert _pet.zoom_factors(0.5) == (1, 2)
        assert _pet.zoom_factors(0.75) == (3, 4)
        assert _pet.zoom_factors(1.0) == (1, 1)
        assert _pet.zoom_factors(1.5) == (3, 2)
        assert _pet.zoom_factors(2.0) == (2, 1)

        # 先归一到 100%，与持久化设置解耦（用户可能正用其它档位）
        p._set_scale(1.0)
        p.root.update()
        base_w, base_h = p.W, p.H
        p._set_scale(1.5)
        p.root.update()
        assert p.W == round(base_w * 1.5) and p.H == round(base_h * 1.5)
        assert p.root.winfo_width() == p.W, "窗口应随缩放变大"
        assert p.cv.winfo_width() == p.W and p.cv.winfo_height() == p.H, "画布应随窗口同步"
        assert _pet.load_settings()["scale"] == 1.5
        if p.pid:  # sprite 模式：帧图真实放大到 192*1.5
            imgs = p._anim_frames("idle")
            assert imgs and imgs[0].width() == 288, imgs[0].width() if imgs else None

        p._set_scale(0.5)
        p.root.update()
        assert p.root.winfo_width() == round(base_w * 0.5)
    finally:
        p._set_scale(1.0)
        p.root.destroy()
    print("ok scaling: 档位分数/窗口尺寸/帧图缩放/持久化")


def test_startup_no_replay(tmp_events):
    """桌宠启动 offset 应跳到文件末尾：不重放历史事件（否则每次启动闪旧提醒）。"""
    import pet as _pet
    saved = _pet.EVENTS_FILE
    _pet.EVENTS_FILE = tmp_events
    try:
        p = _pet.Pet()
        assert p.offset == tmp_events.stat().st_size, "启动应从文件末尾开始"
        p.root.destroy()
    finally:
        _pet.EVENTS_FILE = saved
    print("ok startup: 不重放历史事件")


def test_heartbeat(tmp_root):
    """存活心跳：每 2 秒（第 4 次 poll）刷新一次；窗口关闭、run() 返回后删除。"""
    import pet as _pet
    saved = (_pet.HEARTBEAT, _pet.EVENTS_FILE)
    _pet.HEARTBEAT = tmp_root / "heartbeat"
    _pet.EVENTS_FILE = tmp_root / "events.jsonl"
    try:
        p = _pet.Pet()
        p._polls = 3          # 下一次 poll 是第 4 次 → 刷新
        p.poll()
        assert _pet.HEARTBEAT.exists(), "第 4 次 poll 应刷新心跳"
        _pet.HEARTBEAT.unlink()
        p._polls = 0          # 第 1 次 poll 不该刷新
        p.poll()
        assert not _pet.HEARTBEAT.exists(), "非 2 秒整点不应刷新心跳"
        p._polls = 3
        p.poll()
        assert _pet.HEARTBEAT.exists()
        p.root.after(0, p.root.destroy)   # 一进消息循环就关窗，让 run() 返回
        p.run()
        assert not _pet.HEARTBEAT.exists(), "退出后应删除心跳"
    finally:
        _pet.HEARTBEAT, _pet.EVENTS_FILE = saved
    print("ok heartbeat: 每 2 秒刷新 / 退出即删除")


def test_patrol_step():
    x, d = pet.patrol_step(100, 1, 60, 0.12, 0, 1720)
    assert abs(x - 107.2) < 0.01 and d == 1, "应向右推进 speed*dt"
    x, d = pet.patrol_step(1721, 1, 60, 0.12, 0, 1720)
    assert x == 1720 and d == -1, "超出右界应贴界并折返向左"
    x, d = pet.patrol_step(3, -1, 60, 0.12, 0, 1720)
    assert x == 0 and d == 1, "超出左界应贴界并折返向右"
    # 副屏在主屏左侧（x 为负）：负坐标边界同样成立
    x, d = pet.patrol_step(-1079, -1, 60, 0.12, -1080, -200)
    assert x == -1080 and d == 1, "负坐标副屏左界折返"
    x, d = pet.patrol_step(-201, 1, 60, 0.12, -1080, -200)
    assert x == -200 and d == -1, "负坐标副屏右界折返"
    x, d = pet.patrol_step(500, -1, 60, 0, 0, 1720)
    assert x == 500 and d == -1, "dt=0 不动"
    print("ok patrol_step: 推进/折返/负坐标副屏/静止")


def test_monitor_span():
    # 主屏内取主屏，副屏内取副屏（此机副屏 [-1080,0)）
    lo, hi = pet.monitor_span(960, 500)
    assert lo <= 960 < hi and hi - lo > 0, (lo, hi)
    lo2, hi2 = pet.monitor_span(-500, 500)
    if lo2 != 0 or hi2 != 1920:  # 单屏机器回退主屏，双屏机器应是副屏
        assert lo2 <= -500 < hi2, (lo2, hi2)
    print(f"ok monitor_span: 主屏({lo},{hi}) 副屏查询({lo2},{hi2})")


def test_t001_state_maps():
    assert pet.STATE_ANIM["attention"] == ("review", 1.0), "权限确认应播 review"
    assert "review_wait" in pet.STATE_ANIM and "glance" in pet.STATE_ANIM
    for st in pet.STATE_ANIM:
        assert st in ("idle", "working", "done", "greet", "attention", "oops",
                      "sleep", "review_wait", "glance"), st
    print("ok T001 状态映射: attention=review / review_wait / glance")


def test_multi_session(tmp_pets_v1):
    """多任务并行（用户核心诉求）：A 完成提醒"B 还在继续"，working 气泡点名。"""
    import pet as _pet
    saved = _pet.PETS_DIR
    _pet.PETS_DIR = tmp_pets_v1
    try:
        p = _pet.Pet(pet_id="v1pet")
        p.muted = True
        # A、B 两个任务先后开工
        p.on_event("UserPromptSubmit", "sa", "alpha")
        assert p.state == "working"
        p.tick()
        assert "alpha" in p.bubble_text, f"working 气泡应点名: {p.bubble_text}"
        p.on_event("UserPromptSubmit", "sb", "beta")
        p.tick()
        assert "alpha" in p.bubble_text and "beta" in p.bubble_text
        # A 完成、B 还在跑：提醒点名 + 宠物保持 working（继续巡逻）
        p.on_event("Stop", "sa", "alpha")
        assert p.state == "working", "B 还在继续，不应庆祝收工"
        assert p.bubble_text == "✅ alpha 任务完成！（beta 还在继续）", p.bubble_text
        # 最后一个也完成：全套收工
        p.on_event("Stop", "sb", "beta")
        assert p.state == "done"
        assert p.bubble_text == "✅ beta 任务完成！", p.bubble_text
        # A 等审阅：优先展示（要人操作）
        p.on_event("UserPromptSubmit", "sa", "alpha")
        p.on_event("PermissionRequest", "sa", "alpha")
        assert p.state == "attention" and p.bubble_text == "📋 alpha 等你审阅"
        # 同目录两个会话重名：加 sid 前缀区分
        p.on_event("UserPromptSubmit", "sc", "alpha")
        p.on_event("Stop", "sc", "alpha")
        assert p.bubble_text.startswith("✅ alpha·sc 任务完成"), p.bubble_text
        p.root.destroy()
    finally:
        _pet.PETS_DIR = saved
    print("ok multi_session: A完成B继续/全部收工/审阅优先/重名区分")


def test_t001_runtime(tmp_pets_v1):
    """v1 皮肤无 look 行禁用张望；done 收尾 30s 后触发 review_wait。"""
    import pet as _pet
    saved = _pet.PETS_DIR
    _pet.PETS_DIR = tmp_pets_v1
    try:
        p = _pet.Pet(pet_id="v1pet")            # 只在临时目录找皮肤
        assert p._skin_anims == {"idle"} and p._look_anims == [], "v1 应无 look 动画"
        p.muted = True
        p.on_event("Stop")
        assert p.state == "done"
        # 熟化会话 done 到期 → 下一个 tick 应预约 followup 并回 idle
        p.sessions[""]["state_ts"] = time.time() - _pet.TEMP_STATE_SECONDS - 1
        p.tick()
        assert p.state == "idle" and p.review_followup_at > 0, "done 收尾应预约 review_wait"
        p.review_followup_at = time.time() - 1   # 快进 30 秒
        p.tick()
        assert p.state == "review_wait" and p.bubble_text == "看看我的成果？"
        p.root.destroy()
    finally:
        _pet.PETS_DIR = saved
    print("ok T001 runtime: v1 禁张望 / done→review_wait 调度")


def test_bundled_pets():
    """内置皮肤开箱即用：默认形象存在且帧完整。"""
    d = pet.bundled_default()
    assert d, "仓库应至少内置一只皮肤"
    assert d == "kun", f"坤坤桌宠开箱默认应是坤坤，实际 {d}"
    meta = json.loads((pet.skin_dir(d) / "meta.json").read_text(encoding="utf-8"))
    fdir = pet.skin_dir(d) / "frames"
    for anim, (_, n) in meta["anims"].items():
        for i in range(n):
            assert (fdir / f"{anim}_{i}.png").exists(), f"缺帧 {d}/{anim}_{i}"
    total = sum(v[1] for v in meta["anims"].values())
    print(f"ok bundled: 默认形象 {d}（{total} 帧完整）")


def test_patrol_toggle():
    import pet as _pet
    initial = _pet.load_settings()["patrol"]   # 用户可能改过开关，测完恢复
    _pet.save_settings(patrol=True)
    try:
        p = _pet.Pet()
    except Exception as e:
        print(f"skip patrol toggle: {e}")
        return
    try:
        assert p.patrol_on is True, "设置 patrol=True 时应开启巡逻"
        p.root.update()  # 让初始 geometry 落定，否则基准坐标是未生效的旧值
        p.muted = True
        p._set_patrol(False)
        assert _pet.load_settings()["patrol"] is False
        p.on_event("UserPromptSubmit")
        p.tick()
        assert p.bubble_text.startswith("🐾 工作中"), f"关巡逻应显示工作中: {p.bubble_text}"
        x0 = p.root.winfo_x()
        for _ in range(10):
            p.tick(); p.root.update()
        assert p.root.winfo_x() == x0, "关闭巡逻后 working 状态不应移动窗口"
        p._set_patrol(True)
        p.tick()
        assert p.bubble_text.startswith("🐾 巡逻中"), f"开巡逻应显示巡逻中: {p.bubble_text}"
    finally:
        p._set_patrol(initial)
        p.root.destroy()
    print("ok patrol toggle: 开关持久化/关闭后原地不动/气泡文案跟随开关")


def test_settings_persistence():
    """设置统一持久化：往返读写 / 位置恢复 / 越界位置回默认。"""
    import pet as _pet
    f = _pet.SETTINGS_FILE
    bak = f.read_bytes() if f.exists() else None
    try:
        # 往返
        _pet.save_settings(scale=1.5, patrol=False, muted=True, x=100, y=100)
        s = _pet.load_settings()
        assert s["scale"] == 1.5 and s["patrol"] is False and s["muted"] is True

        # 位置恢复：退出位置 +300+300，下次启动直接落座
        p = _pet.Pet()
        p.root.update()
        p.root.geometry("+300+300")
        p.root.update()
        p._save()
        p.root.destroy()
        p2 = _pet.Pet()
        p2.root.update()
        assert (p2.root.winfo_x(), p2.root.winfo_y()) == (300, 300), "应恢复上次退出位置"

        # 越界位置（换显示器后）→ 回默认右下角
        _pet.save_settings(x=99999, y=99999)
        p2.root.destroy()
        p3 = _pet.Pet()
        p3.root.update()
        assert p3.root.winfo_x() == p3.root.winfo_screenwidth() - p3.W - 40, "越界应回默认位置"
        p3.root.destroy()
    finally:
        f.parent.mkdir(exist_ok=True)
        if bak is None:
            f.unlink(missing_ok=True)
        else:
            f.write_bytes(bak)
    print("ok settings: 往返/位置恢复/越界回默认")


def test_skin_lookup(tmp_root):
    """皮肤查找：用户目录优先于内置；同名时用户覆盖内置；删除只作用于用户目录。"""
    import pet as _pet

    def make(root, pid):
        (root / pid).mkdir(parents=True)
        (root / pid / "meta.json").write_text(
            json.dumps({"id": pid, "version": 1, "anims": {"idle": [0, 1]}}), encoding="utf-8")

    saved = (_pet.PETS_DIR, _pet.BUNDLED_PETS_DIR, _pet.CURRENT_FILE)
    _pet.BUNDLED_PETS_DIR = tmp_root / "bundled"
    _pet.PETS_DIR = tmp_root / "user"
    _pet.CURRENT_FILE = tmp_root / "current.txt"
    try:
        make(_pet.BUNDLED_PETS_DIR, "xm-cat")
        make(_pet.BUNDLED_PETS_DIR, "kun")
        make(_pet.PETS_DIR, "kun")
        assert _pet.skin_dir("xm-cat") == _pet.BUNDLED_PETS_DIR / "xm-cat"
        assert _pet.skin_dir("kun") == _pet.PETS_DIR / "kun", "用户目录应优先"
        assert _pet.skin_dir("nope") is None
        skins = _pet.all_skin_dirs()
        assert list(skins) == ["kun", "xm-cat"] and skins["kun"] == _pet.PETS_DIR / "kun"
        # 当前形象指向内置皮肤也算有效；指向不存在的皮肤则忽略
        _pet.set_current_pet("xm-cat")
        assert _pet.current_pet() == "xm-cat"
        _pet.set_current_pet("ghost")
        assert _pet.current_pet() is None
        # 删除只作用于用户目录；删的是当前形象时切到默认
        _pet.set_current_pet("kun")
        _pet.remove_pet("kun")
        assert not (_pet.PETS_DIR / "kun").exists(), "用户目录里的应被删除"
        assert (_pet.BUNDLED_PETS_DIR / "kun").exists(), "内置的不应被删除"
        assert _pet.current_pet() == _pet.DEFAULT_PET, "删当前形象后应切到默认形象"
    finally:
        _pet.PETS_DIR, _pet.BUNDLED_PETS_DIR, _pet.CURRENT_FILE = saved
    print("ok skin_lookup: 用户优先 / 同名覆盖 / 内置可选中 / 删除只动用户目录")


def test_remove_pet():
    """删除皮肤：目录移除；删当前形象自动切默认；删到最后一只清空选择。"""
    import pet as _pet
    saved = (_pet.PETS_DIR, _pet.BUNDLED_PETS_DIR, _pet.CURRENT_FILE)
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        for pid in ("aaa", "bbb"):
            pdir = root / pid
            (pdir / "frames").mkdir(parents=True)
            (pdir / "meta.json").write_text(
                json.dumps({"id": pid, "version": 1, "anims": {"idle": [0, 1]}}),
                encoding="utf-8")
        _pet.PETS_DIR = root
        _pet.BUNDLED_PETS_DIR = root / "bundled"   # 不存在 → 不会捡到真实内置皮肤
        _pet.CURRENT_FILE = root / "current.txt"
        try:
            _pet.set_current_pet("aaa")
            _pet.remove_pet("bbb")                       # 删非当前
            assert not (root / "bbb").exists() and _pet.current_pet() == "aaa"
            _pet.remove_pet("aaa")                       # 删当前 → 无默认可切
            assert not (root / "aaa").exists() and _pet.current_pet() is None
            # 再放两只：删当前应切到剩下那只
            for pid in ("ccc", "ddd"):
                pdir = root / pid
                (pdir / "frames").mkdir(parents=True)
                (pdir / "meta.json").write_text(
                    json.dumps({"id": pid, "version": 1, "anims": {"idle": [0, 1]}}),
                    encoding="utf-8")
            _pet.set_current_pet("ccc")
            _pet.remove_pet("ccc")
            assert _pet.current_pet() == "ddd", "删当前形象应切到剩下的"
        finally:
            _pet.PETS_DIR, _pet.BUNDLED_PETS_DIR, _pet.CURRENT_FILE = saved
    print("ok remove_pet: 删非当前/删到空/删当前切默认")


if __name__ == "__main__":
    import pet as _pet
    settings_tmp = tempfile.TemporaryDirectory()  # 测试只用临时设置，不读也不写用户真实的 settings.json
    _pet.SETTINGS_FILE = Path(settings_tmp.name) / "settings.json"
    with tempfile.TemporaryDirectory() as d:
        home = Path(d)
        test_read_new_events()
        test_event_map_states()
        test_hooks_contract()
        test_session_states()
        test_hook_subprocess(home)
        test_ensure_running(home)
    test_codex_pet_support()
    test_weather_helpers()
    test_parse_weather()
    test_weather_fetch()
    test_weather_view()
    with tempfile.TemporaryDirectory() as d:
        test_import_pet(Path(d))
    test_bundled_pets()
    test_interactions()
    with tempfile.TemporaryDirectory() as d:
        test_weather_card_layout(Path(d))
    test_weather_menu()
    with tempfile.TemporaryDirectory() as d:
        test_delete_skin_menu(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_weather_flow(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_done_sound(Path(d))
    test_scaling()
    test_patrol_step()
    test_monitor_span()
    test_patrol_toggle()
    test_settings_persistence()
    with tempfile.TemporaryDirectory() as d:
        test_skin_lookup(Path(d))
    test_remove_pet()
    test_t001_state_maps()
    with tempfile.TemporaryDirectory() as d:
        import pet as _pet
        evf = Path(d) / "events.jsonl"
        evf.write_text('{"event":"Stop","ts":1}\n{"event":"Stop","ts":2}\n', encoding="utf-8")
        test_startup_no_replay(evf)
        test_heartbeat(Path(d))
        v1dir = Path(d) / "pets"
        (v1dir / "v1pet").mkdir(parents=True)
        (v1dir / "v1pet" / "meta.json").write_text(
            json.dumps({"id": "v1pet", "version": 1, "anims": {"idle": [0, 1]}}),
            encoding="utf-8")
        test_t001_runtime(v1dir)
        test_multi_session(v1dir)
    settings_tmp.cleanup()
    print("ALL TESTS PASSED")
