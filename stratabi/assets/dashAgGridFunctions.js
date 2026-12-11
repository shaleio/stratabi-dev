/* StrataBI AG Grid functions (dash-ag-grid calls them by name from column_defs).
 *
 * A column with a whole number beyond 2^53 arrives as text, because a browser would round it (core/exact.py). These
 * two show and sort such a column as the numbers they are, digit for digit.
 */
var dagfuncs = (window.dashAgGridFunctions = window.dashAgGridFunctions || {});

(function () {
  /* "-1234567890123456789.5" -> {negative, whole: "1234567890123456789", part: "5"}; null when it is not a number */
  function parse(value) {
    var m = /^(-?)0*(\d*)(?:\.(\d+))?$/.exec(String(value).trim());
    return m && (m[2] || m[3] || /0/.test(String(value))) ? { negative: m[1] === "-", whole: m[2] || "0", part: m[3] || "" } : null;
  }

  /* The text a `format` of integer / number / currency shows: separators, the prefix, `digits` decimals (cut, not
   * rounded: a number this long is shown as it is). A value that is a number already is written the same way. */
  dagfuncs.sbiLongNumber = function (value, prefix, digits) {
    if (typeof value === "number") {
      var shown = Math.abs(value).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
      return (value < 0 ? "−" : "") + prefix + shown;
    }
    var n = parse(value);
    if (!n) { return String(value); }
    var part = digits ? "." + (n.part + "0".repeat(digits)).slice(0, digits) : "";
    return (n.negative ? "−" : "") + prefix + n.whole.replace(/\B(?=(\d{3})+$)/g, ",") + part;
  };

  /* What a number filter compares: the column's text as a number. Beyond 16 digits it compares roughly, as a number
   * filter does; a text filter finds one exact id. */
  dagfuncs.sbiFilterNumber = function (params) {
    var value = params.data ? params.data[params.column.getColDef().field] : null;
    return value === null || value === undefined || value === "" ? null : Number(value);
  };

  /* Sorts text holding numbers by their value; a missing value first, as AG Grid does, and other text last. */
  dagfuncs.sbiCompareLong = function (a, b) {
    var missing = [a, b].map(function (v) { return v === null || v === undefined || v === ""; });
    if (missing[0] || missing[1]) { return missing[0] === missing[1] ? 0 : missing[0] ? -1 : 1; }
    var x = parse(a), y = parse(b);
    if (!x || !y) { return x ? -1 : y ? 1 : String(a) < String(b) ? -1 : String(a) > String(b) ? 1 : 0; }
    if (x.negative !== y.negative) { return x.negative ? -1 : 1; }
    var sign = x.negative ? -1 : 1;
    if (x.whole.length !== y.whole.length) { return x.whole.length < y.whole.length ? -sign : sign; }
    if (x.whole !== y.whole) { return x.whole < y.whole ? -sign : sign; }
    return x.part === y.part ? 0 : x.part < y.part ? -sign : sign;
  };
})();
