#!/usr/bin/env python3
"""_svg_tier0.py — minimal standard-library SVG writer for static charts.

Tier 0 determinism: fixed numeric formatting (coordinates rounded to 3
decimals), fixed element identifiers derived from chart content, no embedded
timestamp other than the footer time supplied by --generated-at.
"""

from __future__ import annotations


def fmt(v: float) -> str:
    return f"{round(v, 3):.3f}"


def esc(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def svg_document(width: int, height: int, body: str) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}">\n{body}\n</svg>\n')


def text(x: float, y: float, s: str, size: int = 12, anchor: str = "start") -> str:
    return (f'<text x="{fmt(x)}" y="{fmt(y)}" font-family="DejaVu Sans, sans-serif" '
            f'font-size="{size}" text-anchor="{anchor}" fill="#111">{esc(s)}</text>')


def line(x1: float, y1: float, x2: float, y2: float, color: str = "#333",
         width: float = 1.0, dash: str | None = None) -> str:
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return (f'<line x1="{fmt(x1)}" y1="{fmt(y1)}" x2="{fmt(x2)}" y2="{fmt(y2)}" '
            f'stroke="{color}" stroke-width="{fmt(width)}"{d}/>')


def rect(x: float, y: float, w: float, h: float, color: str) -> str:
    return (f'<rect x="{fmt(x)}" y="{fmt(y)}" width="{fmt(max(0.0, w))}" '
            f'height="{fmt(max(0.0, h))}" fill="{color}"/>')


def polyline(points: list[tuple[float, float]], color: str = "#06c", width: float = 1.5) -> str:
    pts = " ".join(f"{fmt(x)},{fmt(y)}" for x, y in points)
    return (f'<polyline points="{pts}" fill="none" stroke="{color}" '
            f'stroke-width="{fmt(width)}"/>')


def circle(x: float, y: float, r: float, color: str) -> str:
    return f'<circle cx="{fmt(x)}" cy="{fmt(y)}" r="{fmt(r)}" fill="{color}"/>'


PALETTE = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b"]