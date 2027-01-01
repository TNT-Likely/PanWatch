"""Configure local report fonts and cache without changing the host system."""

import os
from pathlib import Path
import sys
from xml.sax.saxutils import escape


def configure_pdf_resources(bundle: Path, data_dir: Path) -> None:
    if sys.platform == "darwin":
        fonts = [Path("/System/Library/Fonts")]
        families = ["PingFang SC", "Hiragino Sans GB", "Heiti SC"]
    else:
        # A small offline subset covers Windows images without Chinese fonts.
        fonts = [Path(os.environ["SystemRoot"]) / "Fonts", bundle / "fonts"]
        families = ["Microsoft YaHei", "SimSun", "PanWatch Sans"]
    cache = data_dir / "font-cache"
    cache.mkdir(exist_ok=True)
    config = data_dir / "fontconfig.xml"
    directories = "".join(f"<dir>{escape(path.as_posix())}</dir>\n" for path in fonts)
    preferred = "".join(f"<family>{name}</family>" for name in families)
    # WeasyPrint page headers and footers use generic fonts. LastResort
    # claims every code point but renders placeholder glyphs instead of text.
    aliases = "".join(
        f'<alias binding="strong"><family>{generic}</family><prefer>{preferred}</prefer></alias>\n'
        for generic in ("sans-serif", "serif")
    )
    config.write_text(
        '<?xml version="1.0"?>\n<fontconfig>\n'
        f"{directories}<cachedir>{escape(cache.as_posix())}</cachedir>\n"
        "<selectfont><rejectfont><glob>*/LastResort.otf</glob></rejectfont></selectfont>\n"
        f"{aliases}</fontconfig>\n",
        encoding="utf-8",
    )
    os.environ["FONTCONFIG_FILE"] = str(config)
