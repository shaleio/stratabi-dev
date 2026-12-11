"""assets/dashAgGridFunctions.js: long numbers, which arrive as text, are written and sorted digit for digit."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ASSET = Path(__file__).resolve().parents[1] / "stratabi" / "assets" / "dashAgGridFunctions.js"


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_the_grid_functions():
    script = "global.window = {};\n" + ASSET.read_text(encoding="utf-8") + """
const f = window.dashAgGridFunctions, A = "1234567890123456789", B = "1234567890123456790";
const sorted = [B, "7", null, A, "-5", "-1234567890123456789", "10", "1.5", "n/a", "1.25"].sort(f.sbiCompareLong);
const cell = v => ({data: {id: v}, column: {getColDef: () => ({field: "id"})}});
if ([cell("7"), cell(null), cell("-5"), {data: null}].map(f.sbiFilterNumber).join() !== "7,,-5,") { throw new Error("sbiFilterNumber"); }
console.log(JSON.stringify([f.sbiLongNumber(A, "", 0), f.sbiLongNumber("-" + A, "$", 2), f.sbiLongNumber("12345678901234567890.987", "$", 2),
  f.sbiLongNumber(1.5e18, "$", 0), f.sbiLongNumber(-2e18, "", 1), f.sbiLongNumber("n/a", "", 0), f.sbiLongNumber("007", "", 0), f.sbiLongNumber("0", "", 1), sorted]));
"""
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, encoding="utf-8").stdout)
    assert out[:8] == ["1,234,567,890,123,456,789", "\u2212$1,234,567,890,123,456,789.00", "$12,345,678,901,234,567,890.98",
                       "$1,500,000,000,000,000,000", "\u22122,000,000,000,000,000,000.0", "n/a", "7", "0.0"]
    assert out[8] == [None, "-1234567890123456789", "-5", "1.25", "1.5", "7", "10", "1234567890123456789", "1234567890123456790", "n/a"]
