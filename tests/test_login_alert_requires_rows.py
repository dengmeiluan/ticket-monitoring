# -*- coding: utf-8 -*-
"""「某通路要登录」不等于「渠道会话失效」。

实录（2026-12-01）：`ctrip` 的 PC 列表连续 9 次被服务端按未登录处理
（`fetch_paths`: PC/login），同一条渠道的 H5 三路径同期 196 次 ok、
22444 行正常入库。`CtripCrawler.login_suspect` 是**类级**标记，任一条
通路撞上登录墙就置位，于是告警发送器照旧推：

```
⚠ 渠道 ctrip 会话可能已失效
连续 25 轮被服务端按未登录处理
请到配置页「渠道登录」重新登录
```

渠道明明在出数，这句「会话可能已失效」把排查引向错误方向（与
PR #21 修掉的「能力边界轮被当成断供」同一个病根：单通路证据被升级成
渠道级结论）。

修法：哨兵接收本轮 `ch_rows`，**渠道本轮有记录**就按「已恢复」处理
——streak 归零、只在当天留一条 INFO 说明「仅某通路需登录」；若此前
真的告警过，仍补一条「登录态已恢复」闭环。零记录轮次的行为一字不改。
"""
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import crawlers  # noqa: E402
import main as M  # noqa: E402


class _Notifier:
    def __init__(self):
        self.sent = []

    def send(self, title, desp):
        self.sent.append((title, desp))


class _Alerter:
    def __init__(self, nf):
        self.notifier = nf


class _FakeCrawler:
    """只提供哨兵用到的类级标记。"""

    login_suspect = False


_PLAT = "_test_login_alert"


def _setup(monkeypatch):
    monkeypatch.setattr(M, "_sent_save", lambda: None)
    monkeypatch.setitem(M.__dict__, "_SENT_LAST", {})
    monkeypatch.setitem(M.__dict__, "_SENT_CNT", {})
    monkeypatch.setitem(M.__dict__, "_LOGIN_ALERT_STREAK", {})
    monkeypatch.setitem(crawlers.REGISTRY, _PLAT, _FakeCrawler)
    nf = _Notifier()
    al = _Alerter(nf)
    return nf, [( {"platforms": [_PLAT]}, al )]


def _run(un, rows, times=1):
    for _ in range(times):
        M._channel_login_alert_sentinel(un, logging.getLogger("t"), {_PLAT: rows})


def test_data_flowing_suppresses_login_alert(monkeypatch):
    """有记录 → 不按「会话失效」告警（哪怕 login_suspect 一直为真）。"""
    nf, un = _setup(monkeypatch)
    _FakeCrawler.login_suspect = True
    _run(un, 120, times=4)
    assert nf.sent == []
    assert M._LOGIN_ALERT_STREAK.get(_PLAT, 0) == 0


def test_zero_rows_still_alerts_as_before(monkeypatch):
    """零记录轮次行为不变：连续 ≥2 轮才推，且只推一次（当日去重）。"""
    nf, un = _setup(monkeypatch)
    _FakeCrawler.login_suspect = True
    _run(un, 0, times=1)
    assert nf.sent == []
    _run(un, 0, times=2)
    assert len(nf.sent) == 1
    assert "登录" in nf.sent[0][0]


def test_missing_ch_rows_keeps_legacy_behaviour(monkeypatch):
    """没拿到行数（老调用点/异常路径）时退回旧口径：照常计数告警。"""
    nf, un = _setup(monkeypatch)
    _FakeCrawler.login_suspect = True
    for _ in range(2):
        M._channel_login_alert_sentinel(un, logging.getLogger("t"))
    assert len(nf.sent) == 1


def test_recovery_notice_after_data_resumes(monkeypatch):
    """先零记录告警、后恢复出数 → 补一条「登录态已恢复」闭环。"""
    nf, un = _setup(monkeypatch)
    _FakeCrawler.login_suspect = True
    _run(un, 0, times=2)
    assert len(nf.sent) == 1
    _run(un, 50, times=1)
    assert len(nf.sent) == 2
    assert "恢复" in nf.sent[1][0]


def test_call_site_passes_round_rows():
    """接线：主扫描必须把本轮 ch_rows 传进来，否则守卫永远拿不到证据。"""
    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "main.py"), encoding="utf-8").read()
    i = src.index("_channel_login_alert_sentinel(\n                list(zip(")
    seg = src[i:i + 200]
    assert "ch_rows" in seg, seg


def test_skipped_rounds_do_not_accumulate_login_streak(monkeypatch):
    """本轮没跑该渠道（节流/TTL/让位/停用）时，不能按「又一轮被服务端按
    未登录处理」累计——没发请求就没有新的登录证据。

    与 PR #21「非采集轮不算断供」同族；修复前连续 3 轮空转就会推
    「连续 2 轮被服务端按未登录处理」，与事实相反。
    """
    nf, un = _setup(monkeypatch)
    _FakeCrawler.login_suspect = True
    for _ in range(3):
        M._channel_login_alert_sentinel(
            un, logging.getLogger("t"), {}, ran=set())
    assert nf.sent == []
    assert M._LOGIN_ALERT_STREAK.get(_PLAT, 0) == 0
    # 恢复采集且确实零行：旧口径照常（连续 2 轮告警）
    for _ in range(2):
        M._channel_login_alert_sentinel(
            un, logging.getLogger("t"), {_PLAT: 0}, ran={_PLAT})
    assert len(nf.sent) == 1


def test_call_site_passes_ran_platforms():
    """接线：主扫描还要传「本轮真的跑过的渠道」，否则空转轮没法排除。"""
    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "main.py"), encoding="utf-8").read()
    i = src.index("_channel_login_alert_sentinel(\n                list(zip(")
    seg = src[i:i + 240]
    assert "_ran_plats" in seg, seg
