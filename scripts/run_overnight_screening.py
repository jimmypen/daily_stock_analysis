# -*- coding: utf-8 -*-
"""隔夜套利（尾盘选股）运行脚本（本地 / GitHub Actions 通用）。

用法：
    python scripts/run_overnight_screening.py [--max 10] [--force] [--no-notify] [--json-out path]

流程：交易日检查 -> ScreeningService 运行 overnight_arbitrage 策略 -> 打印候选表 -> 飞书推送。
需要 SCREENING_ENABLED=true（工作流中通过 env 注入）。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _fmt_num(value, digits: int = 2, suffix: str = "") -> str:
    try:
        if value is None:
            return "-"
        return f"{float(value):.{digits}f}{suffix}"
    except (TypeError, ValueError):
        return "-"


def _fmt_yi(value) -> str:
    try:
        if value is None:
            return "-"
        return f"{float(value) / 1e8:.1f}亿"
    except (TypeError, ValueError):
        return "-"


def _pick(item: dict, *keys: str):
    """优先取 normalize 后的顶层字段，其次取 raw 里的原始快照字段。"""
    raw = item.get("raw") if isinstance(item.get("raw"), dict) else {}
    for key in keys:
        value = item.get(key)
        if value is None:
            value = raw.get(key)
        if value is not None:
            return value
    return None


def _row_line(rank: int, item: dict) -> str:
    return (
        f"{rank:>2}. {item.get('code', '')} {item.get('name', '')} | "
        f"价 {_fmt_num(_pick(item, 'price'))} | 涨 {_fmt_num(_pick(item, 'change_pct'), 2, '%')} | "
        f"量比 {_fmt_num(_pick(item, 'volume_ratio'))} | 换手 {_fmt_num(_pick(item, 'turnover_rate'), 2, '%')} | "
        f"总市值 {_fmt_yi(_pick(item, 'total_mv'))} | 分 {_fmt_num(_pick(item, 'score', 'final_score'), 1)}"
    )


def _build_feishu_message(result: dict, ts: str) -> str:
    candidates = result.get("candidates") or []
    lines = [
        f"## 🎯 隔夜套利（尾盘选股）候选 · {ts}",
        "",
        f"策略：`{result.get('strategy', 'overnight_arbitrage')}` | 快照 {result.get('snapshot_count')} 只 → 过滤后 {result.get('after_filter_count')} 只 → 入选 {len(candidates)} 只",
        f"快照源：{result.get('snapshot_source') or '-'} | 排序：{result.get('ranking_mode') or '-'}",
    ]
    if candidates:
        lines.append("")
        for idx, item in enumerate(candidates, 1):
            lines.append(_row_line(idx, item))
            reason = (item.get("ranking_reason") or "").strip()
            if reason:
                lines.append(f"    {reason[:160]}")
    else:
        lines.append("")
        lines.append("今日没有同时满足全部硬过滤条件的股票（正常现象，可适当放宽条件）。")
    lines += [
        "",
        "条件：涨幅 3%~5% · 量比>1 · 换手≥5% · 总市值 50~200 亿 · 均线多头(MA5≥MA20≥MA60) · 非ST · 成交额≥1亿",
        "纪律：次日早盘冲高即卖；跌破买入价或 -2% 止损。仅供学习研究，不构成投资建议。",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="隔夜套利尾盘选股")
    parser.add_argument("--strategy", default="overnight_arbitrage")
    parser.add_argument("--max", type=int, default=10, help="最多输出候选数量")
    parser.add_argument("--no-notify", action="store_true", help="不推送飞书")
    parser.add_argument("--force", action="store_true", help="非交易日也运行")
    parser.add_argument("--json-out", default="", help="把结果 JSON 写入文件")
    args = parser.parse_args()

    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    print(f"[{ts}] 隔夜套利选股开始（strategy={args.strategy}, max={args.max}）", flush=True)

    from src.config import get_config

    config = get_config()

    if not args.force:
        from src.core.trading_calendar import get_open_markets_today

        open_markets = get_open_markets_today()
        if "cn" not in open_markets:
            print(f"[{ts}] 今天不是 A 股交易日（open_markets={sorted(open_markets)}），跳过。", flush=True)
            return 0

    from src.services.screening_service import ScreeningService

    service = ScreeningService(config=config)
    try:
        result = service.screen(
            strategy=args.strategy,
            market="cn",
            max_results=args.max,
        )
    except Exception as exc:  # noqa: BLE001
        detail = getattr(exc, "detail", None)
        print(f"[ERROR] 选股失败: {detail or exc}", flush=True)
        return 1

    candidates = result.get("candidates") or []
    print(
        f"快照 {result.get('snapshot_count')} 只 -> 过滤后 {result.get('after_filter_count')} 只 -> 入选 {len(candidates)} 只"
        f"（来源 {result.get('snapshot_source') or '-'}，排序 {result.get('ranking_mode') or '-'}）",
        flush=True,
    )
    for idx, item in enumerate(candidates, 1):
        print(_row_line(idx, item), flush=True)
    for warn in result.get("warnings") or []:
        print(f"[warn] {warn}", flush=True)

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"结果已写入 {out}", flush=True)

    if not args.no_notify:
        from src.notification import NotificationService

        message = _build_feishu_message(result, ts)
        ok = NotificationService().send_to_feishu(message)
        print("飞书推送成功" if ok else "飞书推送失败", flush=True)
        if not ok:
            return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
