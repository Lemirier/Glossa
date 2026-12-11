"""Render KaTeX MathML as scalable TeX glyph outlines for a QTextDocument."""

from pathlib import Path
from threading import local

from PySide6.QtGui import QFontDatabase
from PySide6.QtQml import QJSEngine


ROOT = Path(__file__).resolve().parent
LIBRARIES = (
    ROOT / "console/vendor/katex.min.js",
    ROOT / "assets/mathjax/mml-svg.js",
    ROOT / "assets/mathjax/liteDOM.js",
)
_state = local()

# MathJax's browser distribution checks these during startup. Layout itself
# uses its in-memory DOM adaptor, with no web page or external resource loader.
_ENVIRONMENT = """
var window = this;
var document = {currentScript: {src: "mathjax/mml-svg.js"}, readyState: "complete",
                getElementsByTagName: function () { return []; }};
var location = {href: "mathjax/"};
var console = {log: function () {}, warn: function () {}, error: function () {}};
var MathJax = {startup: {ready: function () {}, typeset: false}, loader: {load: []}};
"""

_TYPESET = """
(function () {
    const modules = MathJax._;
    const adaptor = modules.adaptors.liteAdaptor.liteAdaptor();
    const mathjax = modules.mathjax.mathjax;
    mathjax.handlers.register(new modules.handlers.html.HTMLHandler.HTMLHandler(adaptor));
    const document = mathjax.document("", {
        InputJax: new modules.input.mathml_ts.MathML(),
        OutputJax: new modules.output.svg_ts.SVG({fontCache: "none"})
    });
    // QtSvg skips nested SVG viewports. MathJax uses them to crop the middle
    // strokes of stretchy accents, arrows and delimiters.
    function flattenViewports(svg) {
        const parts = adaptor.tags(svg, "svg").filter(part => part !== svg);
        if (!parts.length) return;
        const defs = adaptor.append(svg, adaptor.node("defs"));
        parts.forEach(function (part, index) {
            const attr = key => adaptor.getAttribute(part, key);
            const [left, top, width, height] = attr("viewBox").split(/\\s+/).map(Number);
            const dx = Number(attr("x")) - left, dy = Number(attr("y")) - top;
            const bounds = {x: left, y: top, width: width, height: height};
            const id = "viewport-" + index;
            const mask = adaptor.node("mask", Object.assign({id: id, maskUnits: "userSpaceOnUse"}, bounds),
                                      [adaptor.node("rect", Object.assign({fill: "white"}, bounds))]);
            adaptor.append(defs, mask);
            const clipped = adaptor.node("g", {mask: "url(#" + id + ")"});
            for (const child of adaptor.childNodes(part).slice()) adaptor.append(clipped, child);
            adaptor.replace(adaptor.node("g", {transform: "translate(" + dx + "," + dy + ")"}, [clipped]), part);
        });
    }
    return function (tex, display, em, ink, textFamily) {
        const html = katex.renderToString(tex, {output: "mathml", displayMode: display,
                                                trust: false, maxSize: 20, strict: "ignore"});
        const mml = html.slice(html.indexOf("<math"), html.lastIndexOf("</math>") + 7);
        const svg = adaptor.firstChild(document.convert(mml, {display: display, em: em, ex: em / 2}));
        const box = adaptor.getAttribute(svg, "viewBox").split(/\\s+/).map(Number);
        // The TeX SVG font uses 1000 outline units per em.
        const width = box[2] * em / 1000, height = box[3] * em / 1000;
        adaptor.setAttribute(svg, "width", String(width));
        adaptor.setAttribute(svg, "height", String(height));
        flattenViewports(svg);
        for (const text of adaptor.tags(svg, "text")) adaptor.setAttribute(text, "font-family", textFamily);
        return {svg: adaptor.outerHTML(svg).replace(/currentColor/g, ink),
                width: width, height: height, ascent: -box[1] * em / 1000};
    };
})()
"""


def _runtime():
    if not hasattr(_state, "runtime"):
        engine = QJSEngine()
        sources = [(_ENVIRONMENT, "environment")]
        sources.extend((path.read_text("utf-8"), path.name) for path in LIBRARIES)
        sources.append((_TYPESET, "typeset"))
        for source, name in sources:
            result = engine.evaluate(source, name)
            if result.isError():
                raise RuntimeError(f"Could not initialize {name}: {result.toString()}")
        _state.runtime = engine, result
    return _state.runtime


def available():
    return all(path.is_file() for path in LIBRARIES)


def render(tex, display, size, color, families):
    engine, typeset = _runtime()
    text_family = families[0]
    if not tex.isascii():
        installed = QFontDatabase.families(QFontDatabase.WritingSystem.SimplifiedChinese)
        text_family = next((family for family in families if family in installed),
                           installed[0] if installed else text_family)
    result = typeset.call([engine.toScriptValue(value) for value in (tex, display, size, color, text_family)])
    if result.isError():
        raise ValueError("Unsupported math expression")
    return (result.property("svg").toString().encode("utf-8"), result.property("width").toNumber(),
            result.property("height").toNumber(), result.property("ascent").toNumber())


def clear():
    if hasattr(_state, "runtime"):
        del _state.runtime
