import os
from pathlib import Path
import sys
from xml.etree import ElementTree

from desktop.m0.pdf_resources import configure_pdf_resources
from desktop.packaging.windows.stage_weasyprint import fallback_characters


def test_macos_system_fonts_and_footer_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("FONTCONFIG_FILE", "old")
    data = tmp_path / "资料 & 缓存"
    data.mkdir()
    configure_pdf_resources(tmp_path / "bundle", data)
    config = Path(os.environ["FONTCONFIG_FILE"])
    assert config == data / "fontconfig.xml"
    root = ElementTree.parse(config)
    assert root.findtext("dir") == "/System/Library/Fonts"
    assert root.findtext("cachedir") == (data / "font-cache").as_posix()
    assert root.findtext("selectfont/rejectfont/glob") == "*/LastResort.otf"
    for generic in ("serif", "sans-serif"):
        alias = root.find(f"alias[family='{generic}']")
        assert "Hiragino Sans GB" in [family.text for family in alias.findall("prefer/family")]


def test_windows_font_order_and_offline_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("FONTCONFIG_FILE", "old")
    monkeypatch.setenv("SystemRoot", str(tmp_path / "Windows"))
    bundle = tmp_path / "PanWatch & 测试"
    configure_pdf_resources(bundle, tmp_path)
    root = ElementTree.parse(os.environ["FONTCONFIG_FILE"])
    assert [node.text for node in root.findall("dir")] == [
        (tmp_path / "Windows/Fonts").as_posix(), (bundle / "fonts").as_posix(),
    ]
    for alias in root.findall("alias"):
        preferred = [name.text for name in alias.findall("prefer/family")]
        assert preferred[0] == "Microsoft YaHei"
        assert preferred[-1] == "PanWatch Sans"


def test_offline_subset_covers_stock_names_and_report_symbols():
    chars = fallback_characters()
    for text in ("贵州茅台、药明康德、钛白粉", "滙豐控股、騰訊、臺灣積體電路、鈦", "沪深300 ETF © ±5% ¥ € ↑"):
        assert set(map(ord, text)) <= chars
    assert len(chars) < 12_000
