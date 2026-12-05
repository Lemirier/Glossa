"""Sovereign prismatic rime & crystalline frost wreath ('曜霜折光环') for Glossa's 4th state."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPicture,
    QPolygonF,
    QRadialGradient,
)


# Swept seraphic feather-ice plumes flowing harmoniously with the crescent's wind current
# (tangentially swept back like Chaos's frosted wings instead of stiff radial spokes).
# Tuple: (arc_pos 0..1 from ROOT->TIP, rel_outward_deg from tangent-back, length, bend, fullness)
# Here dir_deg is clockwise from up (0°=up, 90°=right, 180°=down, -90°=left).
PLUMES = (
    # Lower-right delicate trailing frost wisps
    (0.085, 132.0, 12.0, 3.0, 0.72),
    (0.150, 152.0, 16.5, 4.5, 0.85),
    # Primary lower-left seraph wing sweep (sweeping gracefully down-left -> left-up)
    (0.220, -162.0, 24.0, 7.0, 1.02),
    (0.285, -140.0, 29.0, 8.0, 1.12),
    (0.355, -120.0, 27.5, 7.5, 1.08),
    (0.425, -96.0, 24.5, 6.8, 1.00),
    # Secondary mid-left & upper-left swept frost feathers (tapering airily into the upper arch)
    (0.505, -72.0, 21.5, 6.2, 0.92),
    (0.585, -46.0, 18.0, 5.2, 0.84),
    (0.675, -18.0, 14.5, 4.2, 0.74),
    (0.775, 12.0, 11.5, 3.2, 0.66),
    (0.875, 42.0, 9.0, 2.2, 0.58),
    # Delicate inward frost-feather wisps cradling the lower-left curve (staying clear of inner filigree)
    (0.255, 22.0, 6.8, -1.5, 0.60),
    (0.440, 72.0, 6.6, -1.4, 0.58),
)

# Multi-spire prismatic quartz-ice bouquets inspired by '17 折光 · 雾凇 4K'.
# Clustered organically at 5 sculptural nodes (zero uniform spiky wheel look).
# Tuple: (arc_pos, dir_deg clockwise from up, main_len, main_wid, rose_glint, side_spread_deg)
CRYSTAL_CLUSTERS = (
    (0.185, 166.0, 15.5, 3.9, False, 24.0),
    (0.320, -134.0, 22.5, 5.2, True, 25.0),
    (0.468, -86.0, 20.5, 4.8, False, 24.0),
    (0.628, -36.0, 16.5, 4.0, True, 22.0),
    (0.820, 24.0, 11.0, 2.8, False, 20.0),
)

# Floating frost-crystal diamond sparks strictly inside [10..170]x[10..170]
SPARKS = (
    (20.0, 124.0, 2.5, False, 0.36),
    (13.5, 80.0, 3.0, True, 0.50),
    (36.0, 31.0, 2.4, False, 0.64),
    (84.0, 16.0, 2.2, False, 0.76),
    (128.0, 30.0, 2.7, True, 0.86),
)


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _ease_out(value: float) -> float:
    t = _clamp(value)
    inv = 1.0 - t
    return 1.0 - inv * inv * inv


def _draw_crystal_star(
    painter: QPainter,
    cx: float,
    cy: float,
    r_outer: float,
    r_waist: float,
    hi_col: QColor,
    lo_col: QColor,
    outline_col: QColor,
    *,
    rot_deg: float = 0.0,
) -> None:
    """Paint a razor-crisp 4-point faceted star jewel."""
    painter.save()
    painter.translate(cx, cy)
    if rot_deg:
        painter.rotate(rot_deg)
    center = QPointF(0.0, 0.0)
    outline = QPainterPath()
    for k in range(4):
        a_tip = math.radians(-90.0 + k * 90.0)
        a_prev = a_tip - math.radians(45.0)
        a_next = a_tip + math.radians(45.0)
        pt_tip = QPointF(r_outer * math.cos(a_tip), r_outer * math.sin(a_tip))
        pt_prev = QPointF(r_waist * math.cos(a_prev), r_waist * math.sin(a_prev))
        pt_next = QPointF(r_waist * math.cos(a_next), r_waist * math.sin(a_next))
        painter.setPen(Qt.NoPen)
        painter.setBrush(hi_col)
        painter.drawPolygon(QPolygonF((center, pt_prev, pt_tip)))
        painter.setBrush(lo_col)
        painter.drawPolygon(QPolygonF((center, pt_tip, pt_next)))
        if k == 0:
            outline.moveTo(pt_prev)
        outline.lineTo(pt_tip)
        outline.lineTo(pt_next)
    outline.closeSubpath()
    star_pen = QPen(outline_col, 0.48, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin)
    star_pen.setMiterLimit(6.0)
    painter.setBrush(Qt.NoBrush)
    painter.setPen(star_pen)
    painter.drawPath(outline)
    painter.restore()


class RimeWreath:
    """Sovereign prismatic frost wreath ('曜霜折光环') harmonizing with Chaos / Astra UI."""

    def __init__(self, branch: QPainterPath) -> None:
        self.branch = branch
        length = branch.length()

        def sample_at(frac: float) -> QPointF:
            return branch.pointAtPercent(branch.percentAtLength(_clamp(frac) * length))

        # High-resolution spline sampling so spine, filigree, and halo blade fit the true branch curve
        self._spine_steps = 96
        self._spine_pts = [sample_at(i / self._spine_steps) for i in range(self._spine_steps + 1)]
        self._spine_normals = self._compute_outward_normals(self._spine_pts)

        self.clusters = [
            (sample_at(at), at, angle, c_len, c_wid, rose, spread)
            for at, angle, c_len, c_wid, rose, spread in CRYSTAL_CLUSTERS
        ]

        # Sovereign Chaos / Astra Prismatic Frost Palette
        self.obsidian = QColor("#334057")
        self.silhouette = QColor("#4e617d")
        self.deep_facet = QColor("#6784aa")
        self.facet = QColor("#9cb8d8")
        self.silver = QColor("#e6f0fa")
        self.light = QColor("#fcfdff")
        self.prism_ice = QColor("#cbe3ff")
        self.rose_glint = QColor("#f5ced6")
        self.crimson = QColor("#be2234")
        self.crimson_deep = QColor("#801524")
        self.crimson_bright = QColor("#ea4256")

        # Replay the finished facets as vectors at the painter's actual scale.
        # Only feathers at the advancing frost front still need live geometry.
        self.plumes = []
        for at, angle, height, bend, fullness in PLUMES:
            complete = QPicture()
            recorder = QPainter(complete)
            self._plume(recorder, height, bend, 1.0, fullness)
            recorder.end()
            self.plumes.append((sample_at(at), at, angle, height, bend, fullness, complete))

        # 4x supersampled mature render (720x720) for ultra-clean HiDPI downsampling at zero idle CPU
        self.finished = QImage(720, 720, QImage.Format_ARGB32_Premultiplied)
        self.finished.fill(Qt.transparent)
        painter = QPainter(self.finished)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.scale(4.0, 4.0)
        self._grow(painter, 1.0)
        painter.end()
        self.screen_image = self.finished

    @staticmethod
    def _compute_outward_normals(pts: list[QPointF]) -> list[QPointF]:
        """Compute unit normals pointing strictly OUTWARD from the crescent center (90, 90)."""
        normals: list[QPointF] = []
        n = len(pts)
        cx, cy = 90.0, 90.0
        for i in range(n):
            p_prev = pts[max(0, i - 1)]
            p_next = pts[min(n - 1, i + 1)]
            dx = p_next.x() - p_prev.x()
            dy = p_next.y() - p_prev.y()
            mag = math.hypot(dx, dy) or 1.0
            nx, ny = -dy / mag, dx / mag
            # Flip if pointing inward toward (90, 90)
            if nx * (pts[i].x() - cx) + ny * (pts[i].y() - cy) < 0.0:
                nx, ny = -nx, -ny
            normals.append(QPointF(nx, ny))
        return normals

    def _offset_point(self, u: float, outward_dist: float) -> QPointF:
        """Interpolate a smooth point offset along the true branch normal (negative = inward)."""
        f = _clamp(u) * self._spine_steps
        i0 = min(self._spine_steps - 1, int(math.floor(f)))
        i1 = i0 + 1
        t = f - i0
        p0, p1 = self._spine_pts[i0], self._spine_pts[i1]
        n0, n1 = self._spine_normals[i0], self._spine_normals[i1]
        px = p0.x() + (p1.x() - p0.x()) * t
        py = p0.y() + (p1.y() - p0.y()) * t
        nx = n0.x() + (n1.x() - n0.x()) * t
        ny = n0.y() + (n1.y() - n0.y()) * t
        mag = math.hypot(nx, ny) or 1.0
        return QPointF(px + (nx / mag) * outward_dist, py + (ny / mag) * outward_dist)

    @staticmethod
    def _spine_half_width(u: float) -> float:
        """Sculpted crystalline taper: fuller on lower-left windward curve, needle-fine at tips."""
        body = math.sin(math.pi * _clamp(u)) ** 0.82
        windward = 1.0 + 0.30 * math.exp(-((u - 0.34) / 0.24) ** 2)
        return 0.62 + 1.48 * body * windward

    def _paint_inner_filigree_and_halo(self, painter: QPainter, progress: float) -> None:
        """Curve-fitted platinum astrolabe filigree & Chaos's sculpted tapered crimson halo blade."""
        reveal = _ease_out((progress - 0.22) / 0.68)
        if reveal <= 0.005:
            return

        painter.save()

        # 1. Whisper-fine platinum inner filigree following the exact branch curvature (-9.5px inward)
        plat_shadow = QColor(42, 52, 72, int(round(92 * reveal)))
        plat_hi = QColor(202, 218, 236, int(round(168 * reveal)))
        for seg_start, seg_end in ((0.12, 0.43), (0.77, 0.91)):
            cur_end = seg_start + (seg_end - seg_start) * reveal
            if cur_end <= seg_start + 0.01:
                continue
            steps = 24
            path = QPainterPath(self._offset_point(seg_start, -9.2))
            for k in range(1, steps + 1):
                u = seg_start + (cur_end - seg_start) * (k / steps)
                path.lineTo(self._offset_point(u, -9.2))
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(plat_shadow, 1.4, Qt.SolidLine, Qt.RoundCap))
            painter.drawPath(path)
            painter.setPen(QPen(plat_hi, 0.72, Qt.SolidLine, Qt.RoundCap))
            painter.drawPath(path)

            # Tiny diamond jewel ticks anchoring each filigree arc
            if reveal > 0.55:
                ta = _clamp((reveal - 0.55) / 0.45)
                mid_u = (seg_start + seg_end) * 0.5
                mp = self._offset_point(mid_u, -9.2)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(232, 242, 255, int(round(205 * ta))))
                d = 1.45 * ta
                painter.drawPolygon(QPolygonF((
                    QPointF(mp.x(), mp.y() - d),
                    QPointF(mp.x() + d, mp.y()),
                    QPointF(mp.x(), mp.y() + d),
                    QPointF(mp.x() - d, mp.y()),
                )))

        # 2. Chaos's signature sculpted tapered fractured crimson halo blade along u = 0.47 .. 0.74
        crim_reveal = _ease_out((progress - 0.40) / 0.52)
        if crim_reveal > 0.02:
            # Build TWO sleek tapered crimson crescent blades separated by a crisp fracture gap at u = 0.61
            def draw_tapered_crimson_blade(u0: float, u1: float, peak_u: float, peak_w: float, barb_inward: float = 0.0) -> None:
                cur_u1 = u0 + (u1 - u0) * crim_reveal
                if cur_u1 <= u0 + 0.01:
                    return
                steps = 22
                outer_pts: list[QPointF] = []
                inner_pts: list[QPointF] = []
                mid_pts: list[QPointF] = []
                for k in range(steps + 1):
                    frac = k / steps
                    u = u0 + (cur_u1 - u0) * frac
                    # Sharp needle taper at ends, sculpted blade width toward the fracture corner
                    envelope = math.sin(math.pi * frac) ** 0.70
                    # Extra sharpness near peak_u
                    dist = abs(u - peak_u) / max(0.02, abs(u1 - u0))
                    hw = max(0.16, peak_w * envelope * (1.0 - 0.35 * min(1.0, dist)))
                    base_off = -8.4 - barb_inward * (frac ** 2.4 if peak_u > (u0 + u1) * 0.5 else (1.0 - frac) ** 2.4)
                    outer_pts.append(self._offset_point(u, base_off + hw))
                    inner_pts.append(self._offset_point(u, base_off - hw))
                    mid_pts.append(self._offset_point(u, base_off + hw * 0.32))

                blade = QPainterPath(outer_pts[0])
                for pt in outer_pts[1:]:
                    blade.lineTo(pt)
                for pt in reversed(inner_pts):
                    blade.lineTo(pt)
                blade.closeSubpath()

                grad = QLinearGradient(outer_pts[0], outer_pts[-1])
                grad.setColorAt(0.0, QColor(148, 22, 38, int(round(235 * crim_reveal))))
                grad.setColorAt(0.5, QColor(220, 44, 62, int(round(248 * crim_reveal))))
                grad.setColorAt(1.0, QColor(166, 26, 44, int(round(240 * crim_reveal))))

                painter.setBrush(grad)
                painter.setPen(QPen(QColor(46, 18, 28, int(round(185 * crim_reveal))), 0.55, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
                painter.drawPath(blade)

                # Razor frost-white specular inner edge echoing Chaos's metallic crimson halo
                hi_line = QPainterPath(mid_pts[0])
                for pt in mid_pts[1:]:
                    hi_line.lineTo(pt)
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(QColor(255, 228, 232, int(round(195 * crim_reveal))), 0.55, Qt.SolidLine, Qt.RoundCap))
                painter.drawPath(hi_line)

            # Lower crimson blade swelling up to a sharp inward-swept thorn at u = 0.595
            draw_tapered_crimson_blade(0.470, 0.595, 0.580, 1.38, barb_inward=3.6)
            # Upper crimson blade starting from a sharp offset thorn at u = 0.618 -> needle tip at 0.742
            draw_tapered_crimson_blade(0.618, 0.742, 0.632, 1.32, barb_inward=2.4)

            # Crisp snow-white ruby refraction diamond seated in the fracture gap (u = 0.606)
            if crim_reveal > 0.45:
                ka = _clamp((crim_reveal - 0.45) / 0.55)
                kp = self._offset_point(0.606, -11.4)
                _draw_crystal_star(
                    painter,
                    kp.x(),
                    kp.y(),
                    3.2 * ka,
                    0.95 * ka,
                    self.light,
                    self.crimson_bright,
                    self.obsidian,
                )

        painter.restore()

    def _paint_tapered_spine(self, painter: QPainter, front: float) -> None:
        """Render a sculpted, faceted obsidian-frost crescent spine tapering smoothly to both tips."""
        if front <= 0.005:
            return
        max_idx = max(2, int(round(front * self._spine_steps)))
        pts = self._spine_pts[: max_idx + 1]
        nrms = self._spine_normals[: max_idx + 1]
        n = len(pts)

        outer_edge: list[QPointF] = []
        inner_edge: list[QPointF] = []
        for i in range(n):
            u = i / self._spine_steps
            hw = self._spine_half_width(u)
            if front < 0.995 and i >= n - 5:
                hw *= max(0.18, (n - 1 - i) / 5.0)
            p = pts[i]
            nv = nrms[i]
            outer_edge.append(QPointF(p.x() + nv.x() * hw, p.y() + nv.y() * hw))
            inner_edge.append(QPointF(p.x() - nv.x() * hw, p.y() - nv.y() * hw))

        ribbon = QPainterPath(outer_edge[0])
        for pt in outer_edge[1:]:
            ribbon.lineTo(pt)
        for pt in reversed(inner_edge):
            ribbon.lineTo(pt)
        ribbon.closeSubpath()

        spine_grad = QLinearGradient(26.0, 32.0, 148.0, 146.0)
        spine_grad.setColorAt(0.0, self.light)
        spine_grad.setColorAt(0.38, self.silver)
        spine_grad.setColorAt(0.72, self.facet)
        spine_grad.setColorAt(1.0, self.deep_facet)

        painter.save()
        painter.setBrush(spine_grad)
        painter.setPen(QPen(self.obsidian, 0.78, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPath(ribbon)

        # Shaded inner facet plane (gives 3D beveled ice-bar depth)
        inner_facet = QPainterPath(pts[0])
        for pt in pts[1:]:
            inner_facet.lineTo(pt)
        for pt in reversed(inner_edge):
            inner_facet.lineTo(pt)
        inner_facet.closeSubpath()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(54, 72, 98, 104))
        painter.drawPath(inner_facet)

        # Pure snow-white specular highlight ridge along outer crescent
        glint_path = QPainterPath(pts[0])
        for i in range(1, n):
            u = i / self._spine_steps
            off = self._spine_half_width(u) * 0.44
            p = pts[i]
            nv = nrms[i]
            glint_path.lineTo(QPointF(p.x() + nv.x() * off, p.y() + nv.y() * off))
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(self.light, 0.88, Qt.SolidLine, Qt.RoundCap))
        painter.drawPath(glint_path)

        # Sleek tapered frost-lance finial at lower-right ROOT
        root_p = pts[0]
        root_dir = QPointF(pts[0].x() - pts[1].x(), pts[0].y() - pts[1].y())
        rmag = math.hypot(root_dir.x(), root_dir.y()) or 1.0
        ux, uy = root_dir.x() / rmag, root_dir.y() / rmag
        nx, ny = -uy, ux
        tail_tip = QPointF(root_p.x() + ux * 7.6, root_p.y() + uy * 7.6)
        tail_l = QPointF(root_p.x() + ux * 1.6 + nx * 1.9, root_p.y() + uy * 1.6 + ny * 1.9)
        tail_r = QPointF(root_p.x() + ux * 1.6 - nx * 1.5, root_p.y() + uy * 1.6 - ny * 1.5)
        painter.setBrush(self.silver)
        painter.setPen(QPen(self.obsidian, 0.62, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
        painter.drawPolygon(QPolygonF((root_p, tail_l, tail_tip, tail_r)))
        painter.setPen(Qt.NoPen)
        painter.setBrush(self.deep_facet)
        painter.drawPolygon(QPolygonF((root_p, tail_tip, tail_r)))
        painter.restore()

    def _draw_single_shard(
        self,
        painter: QPainter,
        length: float,
        width: float,
        open_fraction: float,
        *,
        rose_glint: bool = False,
        is_secondary: bool = False,
    ) -> None:
        """Draw one translucent multi-faceted hexagonal quartz/ice-needle shard."""
        f = _ease_out(open_fraction)
        if f <= 0.02:
            return
        L = length * f
        W = width * (0.45 + 0.55 * f)

        base = QPointF(0.0, 0.6)
        sh_l = QPointF(-W * 0.58, -L * 0.40)
        sh_r = QPointF(W * 0.46, -L * 0.32)
        ridge = QPointF(-W * 0.08, -L * 0.46)
        tip = QPointF(0.0, -L)

        # Left sunlit alabaster-frost plane
        left_grad = QLinearGradient(-W * 0.6, -L, 0.0, 0.0)
        left_grad.setColorAt(0.0, self.light)
        left_grad.setColorAt(0.55, self.silver)
        left_grad.setColorAt(1.0, self.prism_ice)
        painter.setPen(Qt.NoPen)
        painter.setBrush(left_grad)
        painter.drawPolygon(QPolygonF((base, sh_l, tip, ridge)))

        # Right refracted glacier-blue & slate depth plane
        right_grad = QLinearGradient(0.0, -L, W * 0.55, 0.0)
        right_grad.setColorAt(0.0, self.rose_glint if rose_glint else self.prism_ice)
        right_grad.setColorAt(0.42, self.facet)
        right_grad.setColorAt(1.0, self.deep_facet)
        painter.setBrush(right_grad)
        painter.drawPolygon(QPolygonF((base, ridge, tip, sh_r)))

        # Crisp translucent obsidian-slate crystal facet contour
        contour = QPen(self.obsidian if not is_secondary else self.silhouette, 0.56 if not is_secondary else 0.48, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin)
        contour.setMiterLimit(6.0)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(contour)
        painter.drawPolygon(QPolygonF((base, sh_l, tip, sh_r)))

        # Internal faceted ridge highlight + razor specular edge
        painter.setPen(QPen(self.light, 0.60, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(sh_l, tip)
        painter.setPen(QPen(QColor(255, 255, 255, 210), 0.46, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(ridge, tip)

        if rose_glint and not is_secondary and f > 0.5:
            # Subtle rose-crimson refractive whisper reflecting Chaos's halo inside hero spires
            painter.setPen(QPen(QColor(216, 52, 72, 130), 0.50, Qt.SolidLine, Qt.RoundCap))
            painter.drawLine(QPointF(W * 0.12, -L * 0.28), QPointF(W * 0.04, -L * 0.70))

    def _draw_crystal_bouquet(
        self,
        painter: QPainter,
        length: float,
        width: float,
        open_fraction: float,
        *,
        rose_glint: bool = False,
        spread_deg: float = 24.0,
    ) -> None:
        """Draw a sculptural 3-spire quartz/rime crystal bouquet (1 hero spire + 2 asymmetric flank shards)."""
        f = _clamp(open_fraction)
        if f <= 0.02:
            return
        # Flanking secondary ice needles bloom slightly behind the hero spire
        sub_f = _clamp((f - 0.14) / 0.86)
        if sub_f > 0.02:
            for ang, l_scale, w_scale in ((-spread_deg, 0.66, 0.72), (spread_deg * 0.86, 0.56, 0.66)):
                painter.save()
                painter.rotate(ang)
                self._draw_single_shard(
                    painter,
                    length * l_scale,
                    width * w_scale,
                    sub_f,
                    rose_glint=False,
                    is_secondary=True,
                )
                painter.restore()
        # Hero primary crystalline spire on top
        self._draw_single_shard(painter, length, width, f, rose_glint=rose_glint, is_secondary=False)

    def _blade(self, painter: QPainter, origin: QPointF, tip: QPointF, width: float) -> None:
        """Razor-sharp 3-facet crystalline ice barb on a swept seraph feather-rime plume."""
        vector = tip - origin
        length = math.hypot(vector.x(), vector.y())
        if length < 0.4:
            return
        normal = QPointF(-vector.y(), vector.x()) * (width / length)
        ridge = origin + vector * 0.46
        left = ridge + normal
        right = origin + vector * 0.28 - normal * 0.66

        painter.setPen(Qt.NoPen)
        painter.setBrush(self.silver)
        painter.drawPolygon(QPolygonF((origin, left, tip, right)))
        painter.setBrush(self.facet)
        painter.drawPolygon(QPolygonF((origin, ridge, tip, right)))

        outline = QPen(self.silhouette, 0.50, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin)
        outline.setMiterLimit(5.0)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(outline)
        painter.drawPolygon(QPolygonF((origin, left, tip, right)))

        painter.setPen(QPen(self.light, 0.52, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(left, tip)

    def _plume(
        self,
        painter: QPainter,
        height: float,
        bend: float,
        open_fraction: float,
        fullness: float,
    ) -> None:
        """Swept seraphic feather-ice plume curving smoothly along the aerodynamic wind stream."""
        f = _ease_out(open_fraction)
        if f <= 0.01:
            return

        def point(t: float) -> QPointF:
            return QPointF(bend * t * t, -height * t)

        spine = QPainterPath(QPointF(0.0, 0.0))
        spine.quadTo(QPointF(bend * 0.22 * f, -height * f * 0.52), point(f))
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(self.obsidian, 1.25, Qt.SolidLine, Qt.RoundCap))
        painter.drawPath(spine)
        painter.setPen(QPen(self.light, 0.80, Qt.SolidLine, Qt.RoundCap))
        painter.drawPath(spine)

        # Swept asymmetric feather barbs (slightly fuller on the trailing windward side)
        tiers = 2 if height < 14.0 else (3 if height < 22.0 else 4)
        for i in range(tiers):
            root = 0.06 + (0.64 / max(1, tiers)) * i
            for side in (-1, 1):
                start = root + (0.045 if side == 1 else 0.0)
                extension = _clamp((f - start) / 0.34)
                if extension <= 0.02:
                    continue
                bias = 1.12 if (side * bend > 0) else 0.88
                offset = height * (0.29 - root * 0.17) * side * fullness * bias
                tip = point(min(1.0, start + 0.45)) + QPointF(offset, 0.0)
                origin = point(start)
                self._blade(
                    painter,
                    origin,
                    origin + (tip - origin) * extension,
                    height * 0.076 * extension * fullness,
                )

        top = _clamp((f - 0.60) / 0.40)
        if top > 0.02:
            self._blade(painter, point(0.60), point(0.60 + 0.40 * top), height * 0.074 * top)

    def _paint_tip_crown(self, painter: QPainter, progress: float) -> None:
        """Razor-crisp frost-crystal & ruby-hearted 8-point star finial at TIP (zero murky fog on white)."""
        bloom = _ease_out((progress - 0.72) / 0.28)
        if bloom <= 0.01:
            return
        tip = self._spine_pts[-1]
        painter.save()
        painter.translate(tip)
        painter.scale(bloom, bloom)

        # Pure white-ice micro luminescence (invisible on white, luminous on dark bark)
        aura = QRadialGradient(QPointF(0.0, 0.0), 9.5)
        aura.setColorAt(0.0, QColor(255, 255, 255, 115))
        aura.setColorAt(0.55, QColor(214, 232, 252, 42))
        aura.setColorAt(1.0, QColor(214, 232, 252, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(aura)
        painter.drawEllipse(QPointF(0.0, 0.0), 9.5, 9.5)

        # Crisp fractured sovereign crimson orbital ring
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(196, 36, 54, 210), 0.76, Qt.SolidLine, Qt.RoundCap))
        ring_r = 5.3
        ring_rect = QRectF(-ring_r, -ring_r, ring_r * 2.0, ring_r * 2.0)
        painter.drawArc(ring_rect, 22 * 16, 140 * 16)
        painter.drawArc(ring_rect, 198 * 16, 146 * 16)

        # Secondary diagonal glacier-slate crystal rays
        _draw_crystal_star(
            painter,
            0.0,
            0.0,
            5.1,
            1.25,
            self.silver,
            self.deep_facet,
            self.obsidian,
            rot_deg=45.0,
        )
        # Primary cardinal frost-white & silver star finial
        _draw_crystal_star(
            painter,
            0.0,
            0.0,
            8.4,
            1.95,
            self.light,
            self.facet,
            self.obsidian,
        )

        # Vivid faceted ruby-crimson diamond heart with pure white specular glint
        ruby_r = 2.05
        ruby = QPolygonF((
            QPointF(0.0, -ruby_r),
            QPointF(ruby_r, 0.0),
            QPointF(0.0, ruby_r),
            QPointF(-ruby_r, 0.0),
        ))
        painter.setBrush(self.crimson)
        painter.setPen(QPen(self.obsidian, 0.52, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
        painter.drawPolygon(ruby)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#FFF8F9"))
        painter.drawEllipse(QPointF(-0.35, -0.35), 0.72, 0.72)
        painter.restore()

    def _paint_sparks(self, painter: QPainter, progress: float) -> None:
        """Delicate hovering 4-point frost crystal motes."""
        for sx, sy, rad, is_crimson, appear_at in SPARKS:
            k = _ease_out((progress - appear_at) / 0.24)
            if k <= 0.02:
                continue
            r = rad * k
            painter.save()
            painter.setOpacity(k * 0.90)
            _draw_crystal_star(
                painter,
                sx,
                sy,
                r,
                r * 0.28,
                self.light,
                self.crimson_bright if is_crimson else self.facet,
                self.obsidian,
            )
            painter.restore()

    def _grow(self, painter: QPainter, progress: float) -> None:
        p = _clamp(progress)
        if p <= 0.0:
            return
        front = min(1.0, p * 1.18)

        # L0: Curve-fitted inner platinum filigree & Chaos's sculpted tapered crimson halo blade
        self._paint_inner_filigree_and_halo(painter, p)

        # L1: Aerodynamically swept seraphic feather-ice plumes blooming along the windward arc
        # QPicture replays in physical DPI units. Cancel that conversion so a
        # finished feather occupies the same logical coordinates as a live one.
        device = painter.device()
        picture = self.plumes[0][-1]
        dpi_x = picture.logicalDpiX() / device.logicalDpiX()
        dpi_y = picture.logicalDpiY() / device.logicalDpiY()
        for node, at, angle, height, bend, fullness, complete in self.plumes:
            opening = _clamp((p * 1.18 - at) / 0.22)
            if opening > 0.0:
                painter.save()
                painter.translate(node)
                painter.rotate(angle)
                if opening >= 1.0:
                    painter.scale(dpi_x, dpi_y)
                    painter.drawPicture(QPointF(), complete)
                else:
                    self._plume(painter, height, bend, opening, fullness)
                painter.restore()

        # L2: Sculpted tapered obsidian-and-frost crescent spine
        self._paint_tapered_spine(painter, front)

        # L3: Sculptural 3-spire prismatic quartz-ice crystal bouquets at 5 organic crest nodes
        for node, at, angle, c_len, c_wid, rose, spread in self.clusters:
            opening = _clamp((p * 1.18 - at - 0.03) / 0.22)
            if opening > 0.0:
                painter.save()
                painter.translate(node)
                painter.rotate(angle)
                self._draw_crystal_bouquet(
                    painter,
                    c_len,
                    c_wid,
                    opening,
                    rose_glint=rose,
                    spread_deg=spread,
                )
                painter.restore()

        # L4: Crowned fractured-halo frost & ruby star finial at TIP + hovering crystal sparks
        self._paint_tip_crown(painter, p)
        self._paint_sparks(painter, p)

    def paint(self, painter: QPainter, progress: float) -> None:
        if progress <= 0.0:
            return
        if progress >= 1.0:
            # Area-filter fine crystal facets for the monitor's real pixel density.
            scale = painter.deviceTransform()
            pixels = max(1, min(self.finished.width(), round(180 * math.hypot(scale.m11(), scale.m12()))))
            if self.screen_image.width() != pixels:
                self.screen_image = self.finished.scaledToWidth(pixels, Qt.SmoothTransformation)
            painter.drawImage(QRectF(0.0, 0.0, 180.0, 180.0), self.screen_image)
        else:
            self._grow(painter, progress)
