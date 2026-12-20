# SPDX-License-Identifier: GPL-3.0-only
import math
from bisect import bisect_left, bisect_right
from functools import lru_cache

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPolygonF

from studio_icons import paint_icon
from model import segment_index
from ui_text import language, tr


BASE = '#161d25'
HEAD = '#1b232c'
RULER = '#141b22'
BORDER = '#2a3440'
MINT = '#68e0cf'
AMBER = '#eab47e'
MUTED = '#9aaabb'
TEXT = '#e3eaf1'
ALIGN = Qt.AlignLeft | Qt.AlignVCenter


@lru_cache(maxsize=8)
def font(size, mono=False, bold=False):
    result = QFont('Consolas' if mono else 'Segoe UI')
    result.setPixelSize(size)
    if bold:
        result.setWeight(QFont.Weight.DemiBold)
    return result


def label(p, area, text, color=TEXT, size=12, mono=False, bold=False, align=ALIGN):
    if area.width() < 5:
        return
    p.setFont(font(size, mono, bold))
    shown = p.fontMetrics().elidedText(text, Qt.ElideRight, int(area.width()))
    p.setPen(QColor(color))
    p.drawText(area, align, shown)


@lru_cache(maxsize=32)
def line_pen(color, width):
    return QPen(QColor(color), width, Qt.SolidLine, Qt.FlatCap)


def line(p, x1, y1, x2, y2, color, width=1):
    p.setPen(line_pen(color, width))
    p.drawLine(QPointF(x1, y1), QPointF(x2, y2))


def flag(p, x, y, height=11, color=AMBER):
    paint_icon(p, QRectF(x-3, y-1, height+3, height+3), 'mark', color)


def headers(t, p, preview=None):
    width = t.track_header_width()
    p.fillRect(QRectF(0, 0, width, t.height()), QColor(HEAD))
    ruler_y = t.ruler_y()
    p.fillRect(QRectF(0, ruler_y, width, t.ruler_height()), QColor(RULER))
    if not t.state or not t.state.selection:
        label(p, QRectF(10, ruler_y, width - 16, t.ruler_height()-1), tr('Temps'), MUTED, 11, True)
    if not t.simple:
        for y, height, title in ((0, t.marker_lane_height, 'Marqueurs'), (t.marker_lane_height,t.drawing_lane_height,'Dessins')):
            if y == 0:
                flag(p, 10, 5)
            else:
                paint_icon(p, QRectF(8,y+(height-15)/2,15,15), 'exposure', MUTED)
            label(p, QRectF(29, y, width - 55, height), tr(title), MUTED, 11)
            tone = MUTED if t.can_add_at_cursor(y==0) else '#556472'
            paint_icon(p, QRectF(width-23,y+(height-15)/2,15,15), 'plus', tone)
            line(p, 0, y+height-.5, t.width(), y+height-.5, BORDER)
    if preview:
        paint_reorder(t, p, preview)
    else:
        rows = [(t.active_media,t.media_top(),t.height()-t.media_top())] if t.simple else t.media_rows()
        media_headers(t, p, rows)
    line(p, width - .5, 0, width - .5, t.height(), '#333f4c')


def media_headers(t, p, rows):
    width = t.track_header_width()
    controls_right = t.media_header_right()
    for track, y, height in rows:
        if t.simple and getattr(t, 'cross_origin', None) and t.gesture in ('move', 'copy', 'transfer'):
            track = t.next_media_track(t.cross_origin[0])
        chosen = track.info.id in getattr(t, 'selected_media_ids', (t.active_media.info.id,))
        top = y if t.simple else y - 3
        h = height - (t.audio_height if not t.simple and track.info.audio_expanded else 0)
        if chosen or getattr(t, 'cross_target', None) == track.info.id:
            p.fillRect(QRectF(0, top, width, h), QColor('#223438'))
            p.fillRect(QRectF(0, top, 2, h), QColor(MINT))
        cy = top + h / 2
        if t.simple:
            paint_icon(p, QRectF(9,cy-7,14,14), 'film', MUTED)
            if t.state and len(t.state.tracks) > 1:
                paint_icon(p, QRectF(width-25,cy-7,14,14), 'down', MUTED)
        else:
            paint_icon(p, QRectF(6,cy-7,14,14), 'down' if track.info.audio_expanded else 'right', MINT if chosen else MUTED)
            paint_icon(p, QRectF(controls_right-25,cy-8,16,16), 'sound' if track.info.audio_enabled else 'mute', MUTED if track.info.audio_enabled else AMBER)
        label(p, QRectF(28, top, controls_right - 57, h), tr(track.info.name), MINT if chosen else '#bfccd9', 12, bold=True)
        if not t.simple and track.info.audio_expanded:
            audio_y = top + h
            size = min(13, t.audio_height-2)
            paint_icon(p, QRectF(12,audio_y+(t.audio_height-size)/2,size,size), 'wave', '#9cb5b2')
            label(p, QRectF(31, audio_y, controls_right - 36, t.audio_height), tr('Audio'), MUTED, 10 if t.audio_height<16 else 11)
            line(p, 0, audio_y - .5, t.width(), audio_y - .5, BORDER)
        if not t.simple:
            line(p, 0, top+height-.5, t.width(), top+height-.5, BORDER)


def paint_reorder(t, p, preview):
    p.save()
    p.setClipRect(0, t.media_top(), t.width(), t.height()-t.media_top())
    p.fillRect(t.rect(), QColor('#10181f'))
    for row in preview.rows():
        track, y, height = row
        top = y - 3
        lifted = track.info.id == t.media_title_drag[0]
        if lifted:
            p.fillRect(0, top-3, t.width(), height+6, QColor(0, 0, 0, 75))
        p.fillRect(0, top, t.width(), height, QColor('#1d343a' if lifted else BASE))
        p.fillRect(0, top, t.track_header_width(), height, QColor(HEAD))
        media_headers(t, p, (row,))
        p.save()
        p.setClipRect(t.track_left(), top, t.track_width(), height, Qt.IntersectClip)
        tracks(t, p, (row,))
        p.restore()
        if lifted:
            p.setPen(QPen(QColor(MINT), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(.5, top+.5, t.width()-1, height-1))
    p.restore()


def ruler_ticks(t):
    minor, major = t.ruler_steps()
    # In seconds mode use whole seconds for spacious graduations, including fractional rates.
    if t.units != 'frames' and t.span() / t.fps >= 4:
        ticks = max(4, min(16, t.track_width() / 48))
        sec = max(1, math.ceil(t.span() / (ticks * t.fps)))
        major = sec * t.fps
        minor = major / 4
    end = min(t.state.length, t.view_start + t.span())
    for index in range(max(0, math.ceil(t.view_start / minor)), math.floor(end / minor) + 1):
        frame = index * minor
        yield frame, major, abs(frame / major - round(frame / major)) < .00001


def compact_tick_center(x, width, ratio):
    # On the raster strip, odd pixel widths are sharp at a pixel centre, even ones at an edge.
    columns = max(1, math.floor(width * ratio + .5))
    phase = .5 if columns % 2 else 0.
    return (math.floor(x * ratio - phase + .5) + phase) / ratio


def ruler(t, p):
    left, top = t.track_left(), t.ruler_y()
    p.fillRect(QRectF(t.track_header_width(), top, t.width() - t.track_header_width(), t.ruler_height()), QColor(RULER))
    if not t.simple:
        line(p, 0, t.media_top() - .5, t.width(), t.media_top() - .5, BORDER)
    if not t.state or not t.state.length:
        return
    p.setFont(font(10, True))
    metrics = p.fontMetrics()
    readouts=t.frame_readouts(metrics)
    labels=[]
    ratio=t.devicePixelRatioF()
    span, width = t.span(), t.track_width()
    for frame,major,large in ruler_ticks(t):
        if t.simple and not large: continue
        x = left + (frame - t.view_start) / span * width
        x = left + compact_tick_center(x-left, 2, ratio) if t.simple else x+.5
        if large:
            if not t.simple:
                line(p, x, t.media_top() - 6, x, t.media_top() - 1, '#788794')
                if x > left + 1:
                    line(p, x, t.media_top(), x, t.height(), '#27313b')
                    line(p, x, 0, x, top, '#2b3540')
            text = str(round(frame)) if t.units == 'frames' else (f'{round(frame / t.fps):02d}s' if major >= t.fps else t.tick_label(round(frame)))
            label_width = metrics.horizontalAdvance(text) + 2
            area=QRectF(x-label_width/2,top,label_width,15)
            if area.left()<0 or area.right()>t.width(): continue
            if labels and area.left()<labels[-1][0].right()+4:
                if frame!=t.state.length or len(labels)<2: continue
                labels.pop()
            labels.append((area,text))
        elif not t.simple:
            line(p, x, t.media_top() - 3, x, t.media_top() - 1, '#475561')
    t.ruler_text_left=labels[0][0].left() if labels else left
    for area,text in labels:
        if any(area.intersects(badge.adjusted(-2,0,2,0)) for _,badge,_ in readouts): continue
        p.fillRect(area,QColor(RULER))
        label(p,area,text,'#9cabb9',10,True,align=Qt.AlignCenter)
    return readouts


def cover(p, dest, image):
    if dest.width() <= 0 or dest.height() <= 0 or image.isNull():
        return
    scale = max(dest.width() / image.width(), dest.height() / image.height())
    w, h = dest.width() / scale, dest.height() / scale
    p.drawImage(dest, image, QRectF((image.width() - w) / 2, (image.height() - h) / 2, w, h))


@lru_cache(maxsize=16)
def card_style(fill, stroke, selected):
    return QPen(QColor(stroke), 1.5 if selected else 1), QColor(fill)


def card(p, t, rect, segment, meta, selected, lower, expanded):
    if segment.media is None:
        return
    fill = '#31625e' if selected else ('#303b50' if lower else '#2d4249' if t.simple else '#2e454c')
    stroke = MINT if selected else '#4a566b' if lower else '#425a62' if t.simple else '#47616c'
    point=getattr(t,'hover_point',None)
    if point is not None and rect.contains(point) and not selected:
        stroke='#91bab7' if not lower else '#a0b4d3'
    if segment.muted:
        fill, stroke = '#303941', '#56606a'
    pen, color = card_style(fill, stroke, selected)
    p.setPen(pen)
    p.setBrush(color)
    p.drawRoundedRect(rect, 3, 3)
    if rect.width() < 8 or t.simple and not segment.muted:
        return
    p.save()
    p.setClipRect(rect.adjusted(1, 1, -1, -1), Qt.IntersectClip)
    if segment.muted:
        x = rect.left() - rect.height()
        while x < rect.right():
            line(p, x, rect.bottom(), x + rect.height(), rect.top(), '#39454d')
            x += 9
    text_y = rect.top()
    if t.simple:
        p.restore()
        return
    text_h = rect.height()
    thumb_left = rect.left() + min(5, max(2, rect.width() * .08))
    text_x = thumb_left
    if rect.width() >= 8:
        images = t.thumbnails.get(meta, segment, expanded, resizing=t.clip_trim.preview_track is not None)
        if expanded:
            text_h = min(27, rect.height() / 2 + 1)
            if len(images)>1:
                y = rect.top() + text_h + 1
                width = (rect.width() - 4) / 7
                for index in range(7):
                    target = QRectF(rect.left() + 2 + index * width, y, width - 1, rect.bottom() - y - 2)
                    cover(p, target, images[min(index, len(images)-1)])
        h = min(27, text_h - 4)
        thumb_width = min(47, rect.width() - 4, max(22, rect.width() * .3))
        thumb = QRectF(thumb_left, rect.top() + (text_h - h) / 2, thumb_width, h)
        if images:
            cover(p, thumb, images[0])
        else:
            p.fillRect(thumb, QColor('#23323c'))
            paint_icon(p, QRectF(thumb.center().x()-8,thumb.center().y()-8,16,16), 'wave' if meta.get('has_video') is False else 'film', '#84949f')
        text_x = thumb.right() + 6
    right = rect.right() - 5
    if not t.simple and right - text_x > 90:
        seconds = f'{segment.length / t.fps:.1f}'.rstrip('0').rstrip('.')
        if language() == 'fr':
            seconds = seconds.replace('.', ',')
        duration = seconds + ' s'
        p.setFont(font(10, True))
        width = p.fontMetrics().horizontalAdvance(duration) + 2
        label(p, QRectF(right - width, text_y, width, text_h), duration, '#b4c2c8', 10, True, align=Qt.AlignRight | Qt.AlignVCenter)
        right -= width + 6
    label(p, QRectF(text_x, text_y, right - text_x, text_h), meta.get('name', '') + (tr(' · DÉSACTIVÉ') if segment.muted else ''), '#d7eaeb', 11 if text_h < 16 else 12)
    p.restore()


def waveform(p, t, segment, media, y, x1, x2, enabled):
    if segment.media is None:
        return
    left, right = max(t.track_left(), x1), min(t.track_right(), x2)
    wave = t.wave.get(segment.media)
    mid = y + t.audio_height / 2
    amplitude = t.audio_height / 2 - 2
    tint = '#61716f' if segment.muted or not enabled else '#68aa9e'
    line(p, left, mid, right, mid, tint)
    if wave is None or not len(wave):
        return
    frames = max(1, media.get('frames', segment.end))
    path = QPainterPath()
    for x in range(math.ceil(left), math.ceil(right), 2):
        offset = min(segment.length-1,(x - x1) / max(1, x2 - x1) * segment.length)
        frame = segment.source_frame(offset)
        idx = max(0, min(len(wave) - 1, int(frame / frames * len(wave))))
        amp = min(amplitude, float(wave[idx]) * amplitude)
        path.moveTo(x, mid - amp)
        path.lineTo(x, mid + amp)
    p.setPen(QPen(QColor(tint), 1.3, Qt.SolidLine, Qt.FlatCap))
    p.drawPath(path)


def simple_strip(t):
    bar=t.simple_track_rect()
    segments=t.clip_trim.displayed_track(t.active_media).segments
    ratio=t.devicePixelRatioF()
    span=t.span()
    signature=(bar.width(),bar.height(),t.view_start,span,ratio)
    cached=getattr(t,'_simple_strip',None)
    if cached is not None and segments is cached[0] and signature==cached[1]:
        return cached[2],cached[3]
    image=QImage(math.ceil(bar.width()*ratio),math.ceil(bar.height()*ratio),QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio); image.fill(Qt.transparent)
    ink=QPainter(image); ink.setRenderHint(QPainter.Antialiasing); ink.setPen(Qt.NoPen)
    tick_spans=[]
    gap_pixels=max(1,round(3*ratio))
    pixel_width=bar.width()*ratio
    for index,at,segment in segment_index.visible(segments,t.view_start,t.view_start+span):
        if segment.media is None: continue
        start=(at-t.view_start)/span*pixel_width
        end=(at+segment.length-t.view_start)/span*pixel_width
        left_pixel,right_pixel=round(start),round(end)
        available=right_pixel-left_pixel-1
        if available<0: continue
        # Reserve one physical pixel for the clip even when its two gutters would meet.
        if index>0 and segments[index-1].media is not None:
            after_cut=math.floor(start-gap_pixels/2+.5)+gap_pixels
            left_pixel+=min(after_cut-left_pixel,available//2)
        if index+1<len(segments) and segments[index+1].media is not None:
            before_cut=math.floor(end-gap_pixels/2+.5)
            right_pixel-=min(right_pixel-before_cut,available-available//2)
        # Clip beyond the viewport so its edges cannot create false rounded cuts.
        left=max(left_pixel/ratio,-8)
        right=min(right_pixel/ratio,bar.width()+8)
        if right<=left: continue
        radius=min(6,(right-left)/2)
        rect=QRectF(left,0,right-left,bar.height())
        ink.setBrush(QColor('#303941' if segment.muted else '#2d4249'))
        ink.drawRoundedRect(rect,radius,6)
        if segment.muted:
            shape=QPainterPath(); shape.addRoundedRect(rect,radius,6)
            ink.save(); ink.setClipPath(shape)
            for x in range(math.floor(left-bar.height()),math.ceil(right),9):
                line(ink,x,bar.height(),x+bar.height(),0,'#46515a')
            ink.restore()
        if right-left>2*radius:
            tick_spans.append((left+radius,right-radius))
    ink.end()
    t._simple_strip=(segments,signature,image,tick_spans)
    return image,tick_spans


def simple_media(t,p):
    bar=t.simple_track_rect(); track=t.active_media
    base,spans=simple_strip(t)
    # SourceAtop applies selection and cursor highlights inside the cached silhouette.
    surface=base.copy(); ink=QPainter(surface)
    ink.setRenderHint(QPainter.Antialiasing)
    ink.setCompositionMode(QPainter.CompositionMode_SourceAtop)
    ink.translate(-bar.left(),-bar.top())
    if track.info.id in getattr(t,'selected_media_ids',(track.info.id,)) and t.selection_track!='drawing':
        for a,b in t.state.selection_ranges(track.info.id):
            left=max(bar.left(),t.x_for(a)); right=min(bar.right(),t.x_for(b))
            if right>left: ink.fillRect(QRectF(left,bar.top(),right-left,bar.height()),QColor(104,224,207,100))
    t.paint_current_highlight(ink)
    t.paint_hover_highlight(ink)
    simple_ticks(t,ink,spans)
    ink.end()
    p.drawImage(bar.topLeft(),surface)


def simple_ticks(t,p,spans):
    bar=t.simple_track_rect(); index=0; ratio=p.device().devicePixelRatioF()
    centre_y=bar.center().y()
    span=t.span(); track_width=t.track_width()
    major_lines,minor_lines=[],[]
    for frame,_,major in ruler_ticks(t):
        width=2 if major else .75
        x=compact_tick_center((frame-t.view_start)/span*track_width,width,ratio)
        while index<len(spans) and x+width/2>spans[index][1]:
            index+=1
        if index==len(spans): break
        if x-width/2>=spans[index][0]:
            half=bar.height()/2 if major else 5
            centre_x=bar.left()+x
            (major_lines if major else minor_lines).append(QLineF(centre_x,centre_y-half,centre_x,centre_y+half))
    for lines,width in ((minor_lines,.75),(major_lines,2)):
        if lines:
            p.setPen(QPen(Qt.black,width,Qt.SolidLine,Qt.FlatCap))
            p.drawLines(lines)


def media_windows(t, region):
    start, span = t.view_start, t.span()
    if region is None or region.rectCount() == 1 and region.boundingRect().contains(t.rect()):
        return [(start, start + span)]
    # Include rounded borders and subpixel clips adjacent to the damaged columns.
    windows = []
    left, width, top = t.track_left(), t.track_width(), t.media_top()
    for rect in sorted(region, key=lambda r: r.left()):
        if rect.bottom() < top:
            continue
        a = start + max(0, rect.left() - left - 6) / width * span
        b = start + min(width, rect.right() - left + 7) / width * span
        if b <= a:
            continue
        if windows and a <= windows[-1][1]:
            windows[-1] = windows[-1][0], max(windows[-1][1], b)
        else:
            windows.append((a, b))
    return windows


def visible_segments(segments, windows):
    # A long clip may span both dirty columns. Paint it exactly once.
    previous = -1
    for start, end in windows:
        for i, at, segment in segment_index.visible(segments, start, end):
            if i > previous:
                yield at, segment
                previous = i


def tracks(t, p, rows=None, region=None):
    windows = media_windows(t, region)
    if not windows:
        return
    origin, limit, width, span = t.track_left(), t.track_right(), t.track_width(), t.span()
    for track, y, height in t.media_rows() if rows is None else rows:
        track=t.clip_trim.displayed_track(track)
        lower = track.info.id != t.state.tracks[0].info.id
        video_height = t.video_height(track) if rows is None else height - (t.audio_height if track.info.audio_expanded else 0)
        h = video_height - 6
        selected_tracks = getattr(t, 'selected_media_ids', (t.active_media.info.id,))
        ranges = t.state.selection_ranges(track.info.id) if track.info.id in selected_tracks and t.selection_track != 'drawing' else ()
        ranges = t.clip_trim.selection_ranges(track, ranges)
        kinds = [('video', track.segments)]
        if track.info.audio_expanded:
            kinds.append(('audio', track.audio))
        for kind, segments in kinds:
            last_pixel = None
            for at, seg in visible_segments(segments, windows):
                x1 = origin + (at - t.view_start) / span * width
                x2 = origin + (at + seg.length - t.view_start) / span * width
                if x2 <= origin or x1 >= limit or (x2 - x1 < 1 and math.floor(x1) == last_pixel):
                    continue
                last_pixel = math.floor(x1)
                meta = t.media.get(seg.media, {})
                if kind == 'audio':
                    waveform(p, t, seg, meta, y + video_height - 3, x1, x2, track.info.audio_enabled)
                    continue
                left = max(origin + 1.5, x1 + 2)
                right = min(limit - .5, x2 - 2)
                rect = QRectF(left, y + .5, max(1, right - left), h)
                chosen = any(a <= at and b >= at + seg.length for a, b in ranges)
                card(p, t, rect, seg, meta, chosen, lower, track.info.audio_expanded and h >= 36)
        for a, b in ranges:
            left = max(t.track_left(), t.x_for(a))
            right = min(t.track_right(), t.x_for(b))
            if right <= left:
                continue
            p.fillRect(QRectF(left,y,right-left,h+1),QColor(104,224,207,62))
            line(p, left, y+1, right, y+1, MINT, 2)
            line(p, left, y+h-1, right, y+h-1, MINT, 2)
            line(p, left + 1, y, left + 1, y + h, MINT, 2)
            line(p, right - 1, y, right - 1, y + h, MINT, 2)


def marker_areas(t, region=None):
    if not t.state or not t.state.frame_markers:
        return
    points = t.state.frame_markers
    bar=t.simple_track_rect()
    y,h=(bar.top(),bar.height()) if t.simple else (0,t.marker_lane_height-1)
    if region is not None and not y <= region.y() <= y+h:
        return
    left, right = t.track_left(), t.track_right()
    start, end = t.view_start, t.view_start + t.span()
    if region is not None:
        start = max(start, t.raw_frame(region.x()-145))
        end = min(end, t.raw_frame(region.x()+145))
    first, last = bisect_left(points,start), bisect_right(points,end)
    last_x = left-8
    for i in range(first,last):
        x = min(t.x_for(points[i])+1, right-10)
        if x-last_x < 4: continue
        last_x = x
        next_x = min(right, t.x_for(points[i+1])) if i+1<len(points) else right
        space = next_x-x-13
        if next_x==right and space<74:
            previous = max(left,t.x_for(points[i-1])+12) if i else left
            text_area=QRectF(max(previous,x-127),y,max(0,min(125,x-previous-2)),h)
        else:
            text_area=QRectF(x+12,y,min(125,max(0,space)),h)
        yield i, points[i], QRectF(x,y,11,h), text_area


def marker_label(t, i, frame):
    names = t.state.marker_names
    if names is not getattr(t, '_marker_name_source', None):
        t._marker_name_source, t._marker_name_map = names, dict(names)
    return t._marker_name_map.get(frame,'')


def marker_at(t, point, include_range=False):
    from PySide6.QtGui import QFontMetrics
    metrics = QFontMetrics(font(11))
    for index, frame, flag_area, text_area in marker_areas(t,point):
        if flag_area.contains(point) or text_area.contains(point):
            text = marker_label(t,index,frame)
            ink_width=metrics.horizontalAdvance(text)
            on_text = point.x() >= text_area.right()-ink_width if text_area.right()<flag_area.left() else point.x() <= text_area.left()+ink_width
            if flag_area.contains(point) or text and on_text:
                return frame, text
    if include_range and t.state and t.state.marker_notes:
        bar=t.simple_track_rect()
        top,bottom=(bar.top(),bar.bottom()) if t.simple else (0,t.marker_lane_height-1)
        if top<=point.y()<=bottom and t.track_left()<=point.x()<t.track_right():
            notes=t.state.marker_notes
            if notes is not getattr(t,'_hit_marker_notes',None):
                max_end=0
                t._hit_marker_ends=[]
                for start,duration,_ in notes:
                    max_end=max(max_end,start+duration)
                    t._hit_marker_ends.append(max_end)
                t._hit_marker_notes=notes
            frame=t.raw_frame(point.x())
            index=bisect_right(notes,frame,key=lambda note:note[0])-1
            while index>=0 and t._hit_marker_ends[index]>frame:
                start,duration,_=notes[index]
                if frame<start+duration:
                    return start,marker_label(t,index,start)
                index-=1
    return None


def marker_grips(t, point=None):
    if not t.state or not t.state.frame_markers:
        return
    y = t.simple_track_rect().bottom()-2 if t.simple else t.marker_lane_height-3
    if point is not None and not y-5 <= point.y() <= y+2:
        return
    points, notes = t.state.frame_markers, t.state.marker_notes
    if points is not getattr(t,'_grip_points',None) or notes is not t._grip_notes:
        durations = {f:d for f,d,_ in notes}
        edges = []
        for start in points:
            end = start+durations.get(start,1)
            edges.extend(((start,start,end,'left'), (end,start,end,'right')))
        t._grip_edges = sorted(edges)
        t._grip_points, t._grip_notes = points, notes
    left, right = t.track_left(), t.track_right()
    xlo, xhi = (left,right) if point is None else (point.x()-4,point.x()+4)
    if xhi<left or xlo>right:
        return
    low = bisect_left(t._grip_edges,(t.raw_frame(xlo-12),))
    high = bisect_right(t._grip_edges,(t.raw_frame(xhi+12),float('inf')))
    for boundary,start,end,part in t._grip_edges[low:high]:
        x1, x2 = t.x_for(start), t.x_for(end)
        # Separate handles on a shared boundary and keep a one-frame marker grabbable.
        if x2-x1<8:
            x1 = min(right-8,x1) if left<=x1<=right else x1
            x2 = x1+8
        x = x1+1.5 if part=='left' else x2-1.5
        if left<=x<=right and xlo<=x<=xhi:
            yield start,end,part,x,y


def marker_grip_at(t, point):
    return min(marker_grips(t,point), key=lambda grip:(abs(grip[3]-point.x()), -grip[0]), default=None)


def markers(t, p):
    drag=t.marker_drag
    if t.state.marker_notes:
        notes=t.state.marker_notes
        excluded=drag.source if drag.destination is not None else None
        if notes is not getattr(t,'_range_source',None) or excluded!=t._range_excluded:
            ranges=[]
            for f,d,_ in notes:
                if d<=1 or f==excluded: continue
                if ranges and f<=ranges[-1][1]:
                    ranges[-1]=(ranges[-1][0],max(ranges[-1][1],f+d))
                else: ranges.append((f,f+d))
            t._range_source=notes
            t._range_excluded=excluded
            t._marker_ranges=ranges
            t._marker_ends=[end for _,end in ranges]
        y=t.simple_track_rect().bottom()-2 if t.simple else t.marker_lane_height-3
        i=bisect_right(t._marker_ends,t.view_start)
        while i<len(t._marker_ranges):
            start,end=t._marker_ranges[i]
            if start>=t.view_start+t.span(): break
            left=max(t.track_left(),t.x_for(start))
            right=min(t.track_right(),t.x_for(end))
            if right>left: p.fillRect(QRectF(left,y,right-left,2),QColor('#bd9566'))
            i+=1
    for i, frame, area, text_area in marker_areas(t):
        if drag.destination is not None and drag.source==frame:
            continue
        hover = getattr(t,'hover_marker',None)==frame
        selected = t.state.position==frame
        x = area.left()
        if hover or selected:
            p.setPen(QPen(QColor('#a78156' if selected else '#685341'), 1))
            p.setBrush(QColor('#514031' if hover else '#41372e'))
            p.drawRoundedRect(area.adjusted(0,.5,0,-.5), 2, 2)
        flag(p, x, area.center().y()-6, 12, '#ffcf96' if hover or selected else AMBER)
        align = Qt.AlignRight | Qt.AlignVCenter if text_area.right()<x else ALIGN
        label(p, text_area, marker_label(t,i,frame), '#ffe0b9' if hover or selected else '#d8b795', 11, align=align)
    if drag.destination is not None:
        x=min(t.x_for(drag.destination)+1,t.track_right()-10)
        bar=t.simple_track_rect()
        y,h=(bar.top(),bar.height()) if t.simple else (0,t.marker_lane_height-1)
        color='#ffe0b9' if drag.valid() else '#ff8b81'
        start_x=max(t.track_left(),t.x_for(drag.destination))
        end_x=min(t.track_right(),t.x_for(drag.end))
        if end_x>start_x:
            line(p,start_x,y+h-2,end_x,y+h-2,color,2)
        line(p,x,y,x,y+h,color)
        flag(p,x,y+h/2-6,12,color)
        if drag.name:
            label(p,QRectF(x+13,y,min(125,t.track_right()-x-14),h),drag.name,color,11)


def paint(t, p, region=None):
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.fillRect(t.rect(), QColor(BASE))
    preview = t.reorder_preview if t.reorder_preview and t.reorder_preview.destination else None
    headers(t, p, preview)
    readouts=ruler(t, p)
    if not t.state or not t.state.length:
        if preview:
            return
        y=t.media_top()
        height=t.height()-y if t.simple else min(t.height()-y,t.video_height(t.active_media))
        label(p,QRectF(t.track_left()+8,y,t.track_width()-16,height),tr('Votre montage apparaîtra ici.'),MUTED,11,align=Qt.AlignCenter)
        return
    p.save()
    p.setClipRect(QRectF(t.track_left(), 0, t.track_width(), t.height()))
    if t.simple:
        simple_media(t,p)
        t.drawing_track.paint_simple(p)
    else:
        if not preview:
            tracks(t,p,region=region)
        t.paint_current_highlight(p)
        t.paint_hover_highlight(p)
        t.drawing_track.paint(p)
    if t.state.loop_range:
        a, b = t.state.loop_range
        line(p, t.x_for(a), t.height()-2, t.x_for(b), t.height()-2, AMBER, 2)
    x = t.x_for(t.state.position)
    if t.track_left() <= x <= t.track_right():
        x=min(x+.5,t.track_right()-.5)
        y=t.media_top()-1 if t.simple else t.ruler_y()+16
        if not t.simple: line(p,x,0,x,t.ruler_y(),MINT,1.5)
        line(p, x, y, x, t.height(), MINT, 1.5)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(MINT))
        p.drawPolygon(QPolygonF([QPointF(x-5, y), QPointF(x+5, y), QPointF(x+5, y+5), QPointF(x, y+10), QPointF(x-5, y+5)]))
    markers(t, p)
    t.paint_frame_indicator(p,readouts)
    p.restore()
    t.paint_selection_label(p)
    t.clip_preview.paint(p)
