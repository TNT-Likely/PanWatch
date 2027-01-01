"""Native dependency probes for PanWatch Desktop, including the optional chart runtime."""
from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import metadata
import io
import json
import os
from pathlib import Path
import platform
import sys
import threading
from zoneinfo import ZoneInfo


CHART_WIDTH = 480
CHART_HEIGHT = 300
CANDLE_COLORS = {(22, 163, 74), (220, 38, 38)}
CHART = """<!doctype html>
<meta charset="utf-8">
<style>body{margin:0}#kline_div{width:480px;height:300px}</style>
<div class="quote_title" hidden>PanWatch 测试行情</div>
<div id="kline_div"><canvas id="plot" width="480" height="300"></canvas></div>
<script>
const ctx = document.getElementById('plot').getContext('2d');
const candles = [
  [10, 14, 8, 13], [13, 14, 10, 11], [11, 16, 10, 15],
  [15, 19, 13, 14], [14, 19, 13, 18],
];
for (const [index, [open, high, low, close]] of candles.entries()) {
  const x = 40 + index * 84;
  const y = value => 270 - value * 10;
  ctx.fillStyle = close > open ? '#16a34a' : '#dc2626';
  ctx.fillRect(x + 13, y(high), 2, y(low) - y(high));
  ctx.fillRect(x, y(Math.max(open, close)), 28, Math.abs(y(open) - y(close)));
}
// Signal readiness only after a candle is drawn and Chromium has rendered a frame.
const pixel = ctx.getImageData(45, 155, 1, 1).data;
if (pixel[0] === 22 && pixel[1] === 163 && pixel[2] === 74) {
  requestAnimationFrame(() => requestAnimationFrame(() => {
    document.querySelector('.quote_title').hidden = false;
  }));
}
</script>
""".encode("utf-8")


def require(condition: bool, description: str) -> None:
    if not condition:
        raise RuntimeError(description)


def check_v8(_evidence: Path) -> dict:
    from py_mini_racer import MiniRacer
    from src.platform.marketdata import javascript_runtime

    javascript_runtime.warmup_javascript_runtime()
    require(javascript_runtime._ready, "Production V8 warmup did not initialize a native context")

    def evaluate(input_value: int) -> int:
        context = MiniRacer()
        try:
            return context.eval(f"JSON.parse('[2, 3]').reduce((sum, n) => sum + n, {input_value})")
        finally:
            close = getattr(context, "close", None)
            if callable(close):
                close()

    with ThreadPoolExecutor(max_workers=4) as executor:
        actual = list(executor.map(evaluate, range(8)))
    require(actual == list(range(5, 13)), "Parallel native contexts returned an incorrect JS result")
    return {"warmup": "production", "parallel_contexts": len(actual)}


def check_tradingagents(_evidence: Path) -> dict:
    from tradingagents.agents.state import AgentState
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    from src.modules.automation.tradingagents.agent import TradingAgentsAgent

    wrapper = TradingAgentsAgent()
    require(wrapper._available, wrapper._import_error or "PanWatch could not load TradingAgents")
    require(bool(wrapper.analyst_types and DEFAULT_CONFIG and AgentState), "Incomplete TradingAgents modules")
    return {"graph": TradingAgentsGraph.__name__, "state": AgentState.__name__, "analysts": wrapper.analyst_types}


def check_pdf(evidence: Path) -> dict:
    from pypdf import PdfReader
    from src.modules.reporting.pdf_export import _render_weasyprint, render_analysis_pdf

    fixtures = {
        "primary-zh": (_render_weasyprint("中文报告", "<p>合成持仓风险分析</p>"), "合成持仓风险分析"),
        "report-zh": (render_analysis_pdf("中文报告", "# 模拟股票分析", language="zh-CN"), "模拟股票分析"),
        "report-en": (render_analysis_pdf("Trading report", "# Synthetic holding", language="en-US"), "Synthetic holding"),
    }
    for name, (contents, expected) in fixtures.items():
        path = evidence / f"{name}.pdf"
        path.write_bytes(contents)
        text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(contents)).pages)
        require(expected in text, f"{name}: expected extracted selectable text {expected!r}; found {text!r}")
        footer = "For reference only" if name == "report-en" else "仅供参考,不构成投资建议"
        require(footer in text, f"{name}: missing selectable page footer {footer!r}")
    return {"engine": "weasyprint", "selectable_text_languages": ["zh-CN", "en-US"]}


class ChartHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(CHART)))
        self.end_headers()
        self.wfile.write(CHART)

    def log_message(self, format: str, *args) -> None:
        pass


@contextmanager
def chart_fixture():
    with ThreadingHTTPServer(("127.0.0.1", 0), ChartHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/chart"
        finally:
            server.shutdown()
            thread.join()


async def capture_chart(fixture_url: str, evidence: Path) -> Path:
    from src.platform.marketdata.collectors import screenshot_collector

    class LocalChartCollector(screenshot_collector.ScreenshotCollector):
        def _get_url(self, symbol, market, provider="xueqiu"):
            return fixture_url

    original_dir = screenshot_collector.SCREENSHOT_DIR
    screenshot_collector.SCREENSHOT_DIR = evidence
    collector = LocalChartCollector({"viewport": {"width": 640, "height": 480}})
    try:
        result = await collector.capture("600000", "合成持仓", market="CN", provider="eastmoney")
        require(result is not None and result.exists, "Production collector did not save a K-line screenshot")
        output = evidence / "chart.png"
        Path(result.filepath).replace(output)
        return output
    finally:
        screenshot_collector.SCREENSHOT_DIR = original_dir
        await collector.close()


def check_chart(evidence: Path) -> dict:
    from PIL import Image

    require(os.environ.get("PLAYWRIGHT_SKIP_BROWSER_INSTALL") == "1", "Refuse Playwright CLI installs")
    with chart_fixture() as fixture_url:
        output = asyncio.run(capture_chart(fixture_url, evidence))
    with Image.open(output) as source:
        image = source.convert("RGB")
        require(image.size == (CHART_WIDTH, CHART_HEIGHT), f"Unexpected K-line crop size: {image.size}")
        colors = {color for _, color in image.getcolors(CHART_WIDTH * CHART_HEIGHT)}
        require(CANDLE_COLORS <= colors, "K-line screenshot does not contain both fixture candle colors")
    return {
        "capture": "production collector with local vendor fixture",
        "dimensions": [CHART_WIDTH, CHART_HEIGHT],
        "software_rendering": os.environ.get("PANWATCH_CHROMIUM_SOFTWARE_RENDERING") == "1",
    }


def check_zones(_evidence: Path) -> dict:
    from datetime import datetime

    summer = datetime(2026, 7, 6)
    winter = datetime(2026, 1, 6)
    offsets = {}
    for region in ("Asia/Shanghai", "Asia/Hong_Kong", "America/New_York"):
        zone = ZoneInfo(region)
        offsets[region] = [int(value.replace(tzinfo=zone).utcoffset().total_seconds()) for value in (summer, winter)]
    require(offsets == {
        "Asia/Shanghai": [28800, 28800],
        "Asia/Hong_Kong": [28800, 28800],
        "America/New_York": [-14400, -18000],
    }, f"Incorrect timezone offsets: {offsets}")
    return offsets


def check_notification_dependencies(evidence: Path) -> dict:
    from apprise import AppriseAttachment
    from apprise.manager_plugins import NotificationManager

    schemas = {"bark", "dingtalk", "discord", "lark", "pover"}
    missing = schemas.difference(NotificationManager().schemas(include_disabled=False))
    require(not missing, f"Missing packaged notification plugins: {sorted(missing)}")

    report = evidence / "notification-attachment.txt"
    report.write_text("Synthetic PanWatch report", encoding="utf-8")
    attachments = AppriseAttachment()
    require(attachments.add(str(report)) and len(attachments) == 1,
            "Apprise could not load the local attachment plugin")
    return {"schemas": sorted(schemas), "local_attachment_available": True}


CHECKS = {
    "v8": check_v8, "tradingagents": check_tradingagents, "pdf": check_pdf,
    "chart": check_chart, "tzdata": check_zones, "notifications": check_notification_dependencies,
}


def package_versions() -> dict:
    result = {}
    for name in ("mini-racer", "py-mini-racer", "tradingagents", "playwright", "weasyprint", "tzdata"):
        try:
            result[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            result[name] = None
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--check", choices=CHECKS, action="append")
    options = parser.parse_args(argv)
    evidence = options.evidence_dir.resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    os.environ["PLAYWRIGHT_SKIP_BROWSER_INSTALL"] = "1"
    results = {}
    for name in options.check or CHECKS:
        try:
            results[name] = {"result": "PASS", "observed": CHECKS[name](evidence)}
        except Exception as error:
            results[name] = {"result": "FAIL", "error": str(error)}
        print(f"{results[name]['result']}: {name}", flush=True)
    report = {
        "os": platform.platform(), "architecture": platform.machine(),
        "python": platform.python_version(), "frozen": bool(getattr(sys, "frozen", False)),
        "packages": package_versions(), "checks": results,
    }
    with Path(sys.executable).open("rb") as executable:
        report["executable_sha256"] = hashlib.file_digest(executable, "sha256").hexdigest()
    (evidence / "native-probe.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0 if all(value["result"] == "PASS" for value in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
