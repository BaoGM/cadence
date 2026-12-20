# SPDX-License-Identifier: GPL-3.0-only
"""Non-destructive frame edit model. No GUI or decoder dependency."""
from __future__ import annotations
from dataclasses import dataclass, asdict, replace
from fractions import Fraction
from functools import cached_property
from bisect import bisect_left,bisect_right
import json
import re
import uuid
from pathlib import Path
from track_edits import selected_tracks
from drawing import DrawingKey, load_keys, slice_keys, remove_key_range, relocate_keys, resize_key
from timeline_annotations import Annotations
from timeline_index import SegmentIndex
from diagnostics import trace

RATE = 48000
CHANNELS = 2
SAMPLE_BYTES = 4
MAX_MEDIA_TRACKS = 5

# One index per video and audio lane, independent of the number of undo steps.
segment_index = SegmentIndex(2 * MAX_MEDIA_TRACKS)

# Accept a direct version link, never credentials, tracking parameters or an arbitrary redirect.
_FLOW_LINK = re.compile(
    r'(?i:https://((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}))'
    r'/detail/Version/[1-9][0-9]{0,18}/?', re.ASCII)


def valid_flow_link(value):
    match = isinstance(value, str) and len(value) <= 320 and _FLOW_LINK.fullmatch(value)
    return bool(match and len(match.group(1)) <= 253)


def project_fields(items):
    # Older project readers reject unknown Segment fields even when they are false.
    return {key:value for key,value in items if key not in ('reversed','warp','flow_link','retained_sources','extra_tracks') or value}

def project_version(state,media,review,*,all_media=False):
    if any(seg.flow_link for track in state.tracks for seg in track.segments): return 25
    if state.extra_tracks: return 24
    segments=state.all_segments
    if any(s.warp for s in segments): return 23
    if state.independent_ends: return 22
    if any(s.reversed for s in segments): return 21
    if state.has_image_adjustments: return 20
    if state.marker_styles: return 19
    if state.marker_notes: return 18
    if state.marker_names: return 17
    if state.second_track is not None or not state.track_info.audio_enabled or review.get('reference_track'): return 16
    if len(review.get('references',[]))>1: return 15
    used=media.keys() if all_media else set(state.source_keys)
    if review.get('reference_cadence') or any(m.get('cadence') for k,m in media.items() if k in used): return 14
    if any(m.get('has_video') is False for m in media.values()): return 13
    return 12 if state.frame_markers else 11

def sample_at(frame: int, fps: Fraction) -> int:
    value = Fraction(frame * RATE, 1) / fps
    return (2 * value.numerator + value.denominator) // (2 * value.denominator)

@dataclass(frozen=True)
class Segment:
    media: str | None
    start: int
    end: int
    muted: bool = False
    cut_before: bool = False
    crop: tuple = (0.,0.,1.,1.)
    placement: tuple = (0.,0.,1.,1.)
    rotation: float = 0.
    reversed: bool = False
    warp: tuple = ()
    flow_link: str = ''
    def __post_init__(self):
        import math
        if self.flow_link != '' and (self.media is None or not valid_flow_link(self.flow_link)):
            raise ValueError('Lien Flow invalide.')
        if self.warp != ():
            from time_warp import points
            if self.media is None: raise ValueError('Courbe temporelle invalide.')
            object.__setattr__(self, 'warp', points(self.warp))
        if type(self.reversed) is not bool: raise ValueError('Sens de lecture invalide.')
        if not isinstance(self.rotation,(int,float)) or not math.isfinite(self.rotation) or not -180<=self.rotation<=180: raise ValueError('Rotation de clip invalide.')
        for key in ('crop','placement'):
            value=tuple(getattr(self,key))
            if len(value)!=4 or any(not isinstance(v,(int,float)) or not math.isfinite(v) for v in value): raise ValueError('Cadrage invalide.')
            x,y,w,h=value
            if key=='crop':
                if x<0 or y<0 or w<.001 or h<.001 or x+w>1.000001 or y+h>1.000001: raise ValueError('Recadrage hors image.')
            elif not (-3<=x<=3 and -3<=y<=3 and .001<=w<=4 and .001<=h<=4): raise ValueError('Dimensions invalides.')
            object.__setattr__(self,key,value)
    @property
    def length(self): return self.end - self.start

    def source_frame(self,offset):
        return self.end-1-offset if self.reversed else self.start+offset

    def sliced(self,first,stop):
        if self.reversed:
            return replace(self,start=self.end-stop,end=self.end-first)
        return replace(self,start=self.start+first,end=self.start+stop)


@dataclass(frozen=True)
class TrackInfo:
    id: str = 'media-1'
    name: str = 'Piste 1'
    audio_expanded: bool = False
    audio_enabled: bool = True


@dataclass(frozen=True)
class MediaTrack:
    info: TrackInfo
    segments: tuple[Segment, ...] = ()
    audio_segments: tuple[Segment, ...] | None = None
    exposure: float = 0.
    flip_h: bool = False
    flip_v: bool = False

    @property
    def audio(self): return self.segments if self.audio_segments is None else self.audio_segments

    @property
    def audible(self): return self.audio if self.info.audio_enabled else tuple(replace(s,muted=True) for s in self.audio)

    def clip_at(self, frame, *, audio=False):
        return clip_at(self.audio if audio else self.segments, frame)

    @property
    def audible_keys(self):
        return segment_index.get(self.audio).audible_keys

    @property
    def video_keys(self):
        return segment_index.get(self.segments).sources

    @cached_property
    def video_length(self): return segment_index.length(self.segments)

    @cached_property
    def audio_length(self):
        return self.video_length if self.audio_segments is None else segment_index.length(self.audio_segments)

    @property
    def length(self): return max(self.video_length, self.audio_length)


@dataclass(frozen=True)
class State:
    segments: tuple[Segment, ...] = ()
    exposure: float = 0.0
    position: int = 0
    selection: tuple[int, int] | None = None
    loop_range: tuple[int, int] | None = None
    flip_h: bool = False
    flip_v: bool = False
    audio_segments: tuple[Segment, ...] | None = None
    drawings: tuple[DrawingKey, ...] = ()
    frame_markers: tuple[int, ...] = ()
    track_info: TrackInfo = TrackInfo()
    second_track: MediaTrack | None = None
    selected_clips: tuple[tuple[str, int, int], ...] = ()
    marker_names: tuple[tuple[int, str], ...] = ()
    marker_notes: tuple[tuple[int, int, str], ...] = ()
    marker_styles: tuple[tuple[int, tuple[tuple[int, int, int], ...]], ...] = ()
    gamma: float = 0.
    gamma_enabled: bool = True
    bypassed_exposures: tuple[tuple[str, float], ...] = ()
    retained_sources: tuple[str, ...] = ()
    extra_tracks: tuple[MediaTrack, ...] = ()

    def __post_init__(self):
        if self.extra_tracks and (self.second_track is None or len(self.extra_tracks) > MAX_MEDIA_TRACKS - 2):
            raise ValueError('Nombre de pistes média invalide.')

    @property
    def visible_gamma(self):
        return self.gamma if self.gamma_enabled else 0.

    @property
    def has_image_adjustments(self):
        return bool(self.gamma or not self.gamma_enabled or self.bypassed_exposures)

    def selection_ranges(self, track_id=None):
        if not self.selection:
            return ()
        if not self.selected_clips:
            return (self.selection,)
        spans=sorted({(a,b) for track,a,b in self.selected_clips if track_id is None or track==track_id})
        merged=[]
        for a,b in spans:
            if merged and a<merged[-1][1]:
                merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
            else:
                merged.append((a,b))
        return tuple(merged)

    def selected_range_at(self, frame, track_id=None):
        return next(((a,b) for a,b in self.selection_ranges(track_id) if a<=frame<b), None)

    @property
    def audio(self): return self.segments if self.audio_segments is None else self.audio_segments
    @cached_property
    def length(self): return max(track.length for track in self.tracks)

    @cached_property
    def tracks(self):
        first=MediaTrack(self.track_info,self.segments,self.audio_segments,self.exposure,self.flip_h,self.flip_v)
        return (first,self.second_track,*self.extra_tracks) if self.second_track is not None else (first,)

    def at_position(self, position):
        # Navigation changes only the playhead. Keep track indexes off the serialized state.
        if position == self.position:
            return self
        moved = replace(self, position=position)
        object.__setattr__(moved, 'tracks', self.tracks)
        return moved

    @property
    def all_segments(self): return tuple(seg for track in self.tracks for seg in track.segments+track.audio)

    @cached_property
    def source_keys(self):
        used = (seg.media for seg in self.all_segments if seg.media is not None)
        return tuple(dict.fromkeys((*used, *self.retained_sources)))

    @property
    def independent_ends(self): return any(track.video_length != track.audio_length for track in self.tracks)


def with_tracks(state,tracks):
    first=tracks[0]
    return replace(state,segments=first.segments,audio_segments=first.audio_segments,
                   exposure=first.exposure,flip_h=first.flip_h,flip_v=first.flip_v,
                   track_info=first.info,second_track=tracks[1] if len(tracks)>1 else None,
                   extra_tracks=tuple(tracks[2:]))


def track_state(state,track):
    return with_tracks(state,(track,))


def slice_segments(segments, start, end):
    if end <= start:
        return ()
    result, at = [], 0
    for seg in segments:
        if at >= end:
            break
        stop = at + seg.length
        if stop > start and stop > at:
            if start <= at and stop <= end:
                result.append(seg)
            else:
                result.append(seg.sliced(max(start, at) - at, min(end, stop) - at))
        at = stop
    return tuple(result)


def pad_to(segments, length):
    missing = length - sum(segment.length for segment in segments)
    return segments + (Segment(None, 0, missing),) if missing > 0 else segments


def slice_window(segments, start, end):
    return pad_to(slice_segments(segments, start, end), end - start)


def compact(segments):
    out = []
    for seg in segments:
        if seg.length <= 0: continue
        if out and out[-1].media is None and seg.media is None:
            out[-1] = Segment(None,0,out[-1].length+seg.length)
        elif (out and not seg.cut_before and out[-1].media==seg.media and out[-1].reversed==seg.reversed
              and out[-1].source_frame(out[-1].length)==seg.source_frame(0)
              and out[-1].muted==seg.muted and out[-1].crop==seg.crop and out[-1].warp==seg.warp and out[-1].flow_link==seg.flow_link
              and out[-1].placement==seg.placement and out[-1].rotation==seg.rotation):
            out[-1] = replace(out[-1], start=min(out[-1].start,seg.start),end=max(out[-1].end,seg.end))
        else: out.append(seg)
    return tuple(out)


def clip_at(segments, frame):
    if frame < 0:
        return None
    if isinstance(segments, tuple) and len(segments) >= 16:
        ends = segment_index.get(segments).ends
        index = bisect_right(ends, frame)
        if index < len(segments):
            return index, ends[index-1] if index else 0, segments[index]
        return None
    at = 0
    for index, seg in enumerate(segments):
        stop = at + seg.length
        if at <= frame < stop:
            return index, at, seg
        at = stop
    return None

def locate(segments, index):
    hit=clip_at(segments,index)
    if hit is not None:
        _,at,seg=hit
        return seg.media,seg.source_frame(index-at)
    if index < 0:
        raise IndexError(index)
    return None, 0


def empty_duration(segments,frame):
    at=0; length=0
    for seg in segments:
        end=at+seg.length
        if end>frame:
            if seg.media is not None: break
            length+=end-max(at,frame)
        at=end
    return length


def insert_track_media(track, destination, video_block, audio_block):
    size = sum(segment.length for segment in video_block)
    video, audio = track.segments, track.audio
    filled = min(size, *(empty_duration(pad_to(lane,track.length), destination) for lane in (video,audio)))

    def insert(segments, block):
        left = slice_window(segments, 0, destination)
        right = slice_segments(segments, destination + filled, max(destination, track.length))
        if right:
            right = (replace(right[0], cut_before=True),) + right[1:]
        return compact(left + (replace(block[0], cut_before=True),) + block[1:] + right)

    return replace(track, segments=insert(video, video_block), audio_segments=insert(audio, audio_block))

class Document:
    def __init__(self, fps=Fraction(24)):
        self.drawing_transfer_id = uuid.uuid4().hex
        self.fps = Fraction(fps)
        self.state = State()
        self.media = {}
        self.clear_clipboard()
        self.selected_track_ids = ('media-1',)
        self.active_track_id = 'media-1'
        self.undo_stack = []
        self.redo_stack = []
        self.review = {}
        self.saved_signature = self.signature()
        self.project_path = None

    def signature(self, *, fps=None):
        return (self.state.tracks, self.fps if fps is None else fps, self.state.drawings, self.state.frame_markers, self.state.marker_names, self.state.marker_notes, self.state.marker_styles, self.state.gamma, self.state.gamma_enabled, self.state.bypassed_exposures, self.state.retained_sources, json.dumps(self.review,sort_keys=True))

    def marker_target_ranges(self, frame=None):
        state = self.state
        if not state.length:
            return {}
        if state.selection:
            ranges = {}
            for start, end in state.selection_ranges():
                if ranges:
                    last = next(reversed(ranges))
                    if last + ranges[last] == start:
                        ranges[last] = end - last
                        continue
                ranges[start] = end - start
            return ranges
        target = min(state.position, state.length - 1) if frame is None else frame
        return {target: 1} if 0 <= target < state.length else {}

    def add_timeline_marker(self, frame=None, *, toggle=False):
        state = self.state
        targets = self.marker_target_ranges(frame)
        if not targets:
            return False
        frames = set(state.frame_markers)
        if not state.selection:
            target = next(iter(targets))
            if target in frames:
                if not toggle:
                    return False
                frames.remove(target)
                return self.commit('Supprimer le marqueur', replace(state, frame_markers=tuple(sorted(frames))))
        notes = {start: (duration, body) for start, duration, body in state.marker_notes}
        for start, duration in targets.items():
            text = notes.pop(start, (1, ''))[1]
            if text or duration > 1:
                notes[start] = duration, text
        return self.commit('Ajouter un marqueur', replace(
            state, frame_markers=tuple(sorted(frames | targets.keys())),
            marker_notes=tuple((start, *values) for start, values in sorted(notes.items()))))

    def set_marker_note(self, frame, duration, text, styles=()):
        state = self.state
        if frame not in state.frame_markers or not 1 <= duration <= state.length - frame:
            return False
        notes = [entry for entry in state.marker_notes if entry[0] != frame]
        if text or duration > 1:
            notes.append((frame, duration, text))
        formats = dict(state.marker_styles)
        if styles:
            from review_format import style_runs
            styles = style_runs(styles,text)
        if styles:
            formats[frame] = styles
        else:
            formats.pop(frame,None)
        return self.commit('Modifier le commentaire', replace(state, marker_notes=tuple(sorted(notes)),
                           marker_styles=tuple(sorted(formats.items()))))

    def set_marker_ranges(self, frame, ranges, *, draft=None, follow_position=False):
        state = self.state
        if not ranges or (frame is not None and frame not in state.frame_markers):
            return False
        if any(not 0 <= start < start+duration <= state.length for start,duration in ranges.items()):
            raise ValueError('Plage d’images invalide.')
        frames = set(state.frame_markers)
        labels, styles = dict(state.marker_names), dict(state.marker_styles)
        notes = {f:(d,body) for f,d,body in state.marker_notes}
        _,text = notes.pop(frame,(1,''))
        name = labels.pop(frame,'')
        runs = styles.pop(frame,())
        if frame is None and draft is not None:
            from review_format import style_runs
            text, runs = draft
            runs = style_runs(runs,text)
        frames.discard(frame)
        for start,duration in ranges.items():
            if start in frames:
                raise ValueError('Un marqueur existe déjà au début de cette plage.')
            frames.add(start)
            if name: labels[start] = name
            if runs: styles[start] = runs
            if text or duration>1: notes[start] = duration,text
        position=next(iter(ranges)) if follow_position and state.position==frame else state.position
        return self.commit('Modifier les plages du marqueur',replace(state,position=position,frame_markers=tuple(sorted(frames)),
                    marker_names=tuple(sorted(labels.items())),marker_styles=tuple(sorted(styles.items())),
                    marker_notes=tuple((f,d,body) for f,(d,body) in sorted(notes.items()))))

    def resize_marker(self, source, start, end):
        state=self.state
        if not 0<=start<end<=state.length or (start!=source and start in state.frame_markers):
            return False
        return self.set_marker_ranges(source,{start:end-start},follow_position=True)

    def rename_marker(self, frame, name):
        if frame not in self.state.frame_markers:
            return False
        names = dict(self.state.marker_names)
        name = name.strip()
        if name:
            names[frame] = name
        else:
            names.pop(frame, None)
        return self.commit('Renommer le marqueur', replace(self.state, marker_names=tuple(sorted(names.items()))))

    def move_marker(self, source, dest):
        state=self.state
        if source not in state.frame_markers or dest in state.frame_markers or not 0<=dest<state.length:
            return False
        points=tuple(sorted(dest if f==source else f for f in state.frame_markers))
        names=tuple(sorted((dest if f==source else f,name) for f,name in state.marker_names))
        notes=tuple(sorted((dest if f==source else f,d,text) for f,d,text in state.marker_notes))
        styles=tuple(sorted((dest if f==source else f,runs) for f,runs in state.marker_styles))
        return self.commit('Déplacer le marqueur', replace(state,marker_styles=styles,frame_markers=points,marker_names=names,marker_notes=notes,
                           position=dest if state.position==source else state.position))

    def normalize_tracks(self):
        ids=tuple(t.info.id for t in self.state.tracks)
        chosen=tuple(i for i in ids if i in self.selected_track_ids)
        self.selected_track_ids=chosen or (self.active_track_id if self.active_track_id in ids else ids[0],)
        if self.active_track_id not in self.selected_track_ids: self.active_track_id=self.selected_track_ids[0]

    @property
    def active_track(self):
        self.normalize_tracks()
        return next(t for t in self.state.tracks if t.info.id==self.active_track_id)

    def editable_tracks(self):
        self.normalize_tracks()
        return tuple(t for t in self.state.tracks if t.info.id in self.selected_track_ids)

    def fragment_track_ids(self, start, end):
        tracks = self.editable_tracks()
        if not self.state.selected_clips:
            return self.selected_track_ids
        span = self.state.selected_range_at(start, self.active_track_id)
        if not span or end > span[1]:
            return (self.active_track_id,)
        return tuple(track.info.id for track in tracks
                     if any(a <= start and end <= b for a,b in self.state.selection_ranges(track.info.id)))

    def select_track(self,identity,extend=False):
        if identity not in {t.info.id for t in self.state.tracks}: return
        chosen=set(self.selected_track_ids) if extend else set()
        if extend and identity in chosen:
            if len(chosen)==1: return
            chosen.remove(identity)
        else: chosen.add(identity)
        self.selected_track_ids=tuple(t.info.id for t in self.state.tracks if t.info.id in chosen)
        self.active_track_id=identity if identity in chosen else self.selected_track_ids[0]

    def clipboard_state(self):
        return self.clipboard,self.audio_clipboard,self.drawing_clipboard,self.drawing_clipboard_length,self.marker_clipboard

    def restore_clipboard(self, clipboard):
        self.clipboard,self.audio_clipboard,self.drawing_clipboard,self.drawing_clipboard_length,self.marker_clipboard = clipboard

    def clear_clipboard(self):
        self.clipboard = ()
        self.audio_clipboard = ()
        self.drawing_clipboard = ()
        self.drawing_clipboard_length = 0
        self.marker_clipboard = ()
        self.track_clipboards = {}

    def add_media_track(self):
        tracks=self.state.tracks
        if len(tracks)>=MAX_MEDIA_TRACKS: return False
        identity=uuid.uuid4().hex
        names={t.info.name for t in tracks}
        name=next(f'Piste {i}' for i in range(1,MAX_MEDIA_TRACKS+1) if f'Piste {i}' not in names)
        added=MediaTrack(TrackInfo(identity,name))
        changed=self.commit('Ajouter une piste média',with_tracks(self.state,(*tracks,added)))
        self.select_track(identity)
        return changed

    def remove_media_track(self,identity):
        tracks=tuple(t for t in self.state.tracks if t.info.id!=identity)
        if len(tracks)==len(self.state.tracks): return False
        if not tracks: tracks=(MediaTrack(TrackInfo()),)
        return self.commit('Supprimer la piste média',with_tracks(self.state,tracks))

    def reorder_media_track(self,identity,direction):
        tracks=list(self.state.tracks)
        index=next((i for i,t in enumerate(tracks) if t.info.id==identity),-1)
        destination=index+int(direction)
        if index<0 or not 0<=destination<len(tracks): return False
        tracks.insert(destination,tracks.pop(index))
        return self.commit('Réordonner les pistes média',with_tracks(self.state,tracks))

    def expand_track_audio(self,identity,expanded):
        return self.commit('Afficher la bande audio' if expanded else 'Replier la bande audio',with_tracks(self.state,
            tuple(replace(t,info=replace(t.info,audio_expanded=bool(expanded))) if t.info.id==identity else t for t in self.state.tracks)))

    def enable_track_audio(self,identity,enabled):
        return self.commit('Activer l’audio de la piste' if enabled else 'Désactiver l’audio de la piste',with_tracks(self.state,
            tuple(replace(t,info=replace(t.info,audio_enabled=bool(enabled))) if t.info.id==identity else t for t in self.state.tracks)))

    def transfer_media(self,source_id,target_id,start,end,destination,copy=False):
        tracks={t.info.id:t for t in self.state.tracks}
        if source_id==target_id or source_id not in tracks or target_id not in tracks: return False
        source,target=tracks[source_id],tracks[target_id]
        start,end,destination=int(start),int(end),int(destination)
        if not 0<=start<end<=source.length or not 0<=destination<=self.state.length: return False
        size=end-start
        tracks[target_id]=insert_track_media(target,destination,slice_window(source.segments,start,end),slice_window(source.audio,start,end))
        if not copy:
            def remove(segments): return compact(slice_segments(segments,0,start)+slice_segments(segments,end,source.length))
            tracks[source_id]=replace(source,segments=remove(source.segments),audio_segments=remove(source.audio))
        result=with_tracks(self.state,tuple(tracks[t.info.id] for t in self.state.tracks))
        if target_id not in self.selected_track_ids: self.select_track(target_id)
        self.active_track_id=target_id
        return self.commit('Copier vers une autre piste' if copy else 'Déplacer vers une autre piste',replace(result,position=destination,selection=(destination,destination+size),loop_range=None))

    def set_track_effect(self,label,**fields):
        ids={t.info.id for t in self.editable_tracks()}
        return self.commit(label,with_tracks(self.state,tuple(replace(t,**fields) if t.info.id in ids else t for t in self.state.tracks)))

    def set_track_segments(self,identity,segments,label):
        return self.commit(label,with_tracks(self.state,tuple(replace(t,segments=segments,audio_segments=t.audio)
            if t.info.id==identity else t for t in self.state.tracks)))

    @property
    def dirty(self): return self.signature() != self.saved_signature

    def commit(self, label, new, *, preserve_clip_selection=False):
        if new.bypassed_exposures:
            track_ids = {track.info.id for track in new.tracks}
            new = replace(new, bypassed_exposures=tuple(item for item in new.bypassed_exposures if item[0] in track_ids))
        if new.selected_clips and not preserve_clip_selection and (new.selection!=self.state.selection or new.tracks!=self.state.tracks):
            new=replace(new,selected_clips=())
        markers={f for f in new.frame_markers if 0<=f<new.length}
        notes=tuple((f,min(duration,new.length-f),text) for f,duration,text in new.marker_notes if f in markers and (text or min(duration,new.length-f)>1))
        normalized = dict(frame_markers=tuple(sorted(markers)), marker_notes=notes,
                          marker_styles=tuple((f,runs) for f,runs in new.marker_styles if f in markers),
                          marker_names=tuple((f,name) for f,name in new.marker_names if f in markers))
        # Unchanged tuples are shared by the history and the comments panel.
        changes = {name: value for name,value in normalized.items() if value != getattr(new, name)}
        if changes:
            new = replace(new, **changes)
        if new.position>new.length: new=replace(new,position=max(0,new.length-1))
        if new.selection and new.selection[1]>new.length:
            a,b=new.selection; new=replace(new,selection=(a,new.length) if a<new.length else None)
        if new.loop_range and new.loop_range[1]>new.length: new=replace(new,loop_range=None)
        if new == self.state: return False
        trace('Edit frame=%d->%d selection=%s markers=%d drawings=%d undo_depth=%d',
              self.state.position,new.position,new.selection,len(new.frame_markers),len(new.drawings),len(self.undo_stack)+1)
        self.undo_stack.append((label, self.state, new))
        self.redo_stack.clear()
        self.state = new
        self.normalize_tracks()
        return True

    def undo(self):
        if not self.undo_stack: return False
        item = self.undo_stack.pop()
        self.redo_stack.append(item)
        self.state = item[1]
        self.normalize_tracks()
        return True

    def redo(self):
        if not self.redo_stack: return False
        item = self.redo_stack.pop()
        self.undo_stack.append(item)
        self.state = item[2]
        self.normalize_tracks()
        return True

    def select(self, start, end):
        n = self.state.length
        start, end = max(0, min(start, n)), max(0, min(end, n))
        self.state = replace(self.state, selection=(min(start,end),max(start,end)) if start != end else None,selected_clips=())

    def invert_selection(self):
        state = self.state
        spans = []
        for track in self.editable_tracks():
            identity = track.info.id
            cursor = 0
            for start, end in state.selection_ranges(identity):
                if cursor < start:
                    spans.append((identity, cursor, start))
                cursor = end
            if cursor < state.length:
                spans.append((identity, cursor, state.length))
        spans.sort(key=lambda span: span[1])
        first = spans[0][1:] if spans else None
        updated = replace(state, selection=first, selected_clips=tuple(spans), loop_range=None)
        # Overlapping selections on different tracks share one playback interval.
        self.state = replace(updated, selection=updated.selection_ranges()[0]) if first else updated

    def selected(self):
        if self.state.selection: return self.state.selection
        return (self.state.position, min(self.state.length, self.state.position+1))

    @selected_tracks
    def copy(self, include_audio=True):
        ranges=self.state.selection_ranges() or (self.selected(),)
        segments=tuple(seg for a,b in ranges for seg in slice_window(self.state.segments,a,b))
        if not segments: return 0
        self.clipboard=segments
        self.audio_clipboard=tuple(seg for a,b in ranges for seg in slice_window(self.state.audio,a,b)) if include_audio else ()
        annotations=Annotations.from_state(self.state)
        keys=[]; markers=[]; length=0
        for a,b in ranges:
            block=annotations.slice(a,b,length-a)
            keys.extend(block.drawings)
            markers.extend(block.markers)
            length+=b-a
        if not include_audio and length: self.audio_clipboard=(Segment(None,0,length),)
        self.drawing_clipboard=tuple(keys)
        self.marker_clipboard=tuple(markers)
        self.drawing_clipboard_length=length
        return sum(s.length for s in self.clipboard)

    @selected_tracks
    def cut(self, include_audio=True):
        a,b = self.selected()
        if b <= a: return 0  # Preserve the clipboard at the end of an empty range.
        count = self.copy(include_audio)
        self.delete('Couper les images')
        return count

    @selected_tracks
    def delete(self, label='Supprimer les images'):
        if len(self.state.selection_ranges())>1:
            return self.delete_ranges(self.state.selection_ranges(),label)
        a,b = self.selected()
        if b <= a: return False
        segs = compact(slice_segments(self.state.segments,0,a)+slice_segments(self.state.segments,b,self.state.length))
        audio = compact(slice_segments(self.state.audio,0,a)+slice_segments(self.state.audio,b,self.state.length))
        length = max(sum(s.length for s in segs),sum(s.length for s in audio))
        state=Annotations.from_state(self.state).remove(a,b,True).apply(self.state)
        return self.commit(label,replace(state,segments=segs,audio_segments=audio,position=min(a,max(0,length-1)),selection=None,loop_range=None))

    @selected_tracks
    def paste(self, include_audio=True):
        if not self.clipboard: return False
        at = max(0,min(self.state.position,self.state.length))
        size = sum(s.length for s in self.clipboard)
        segs = compact(slice_window(self.state.segments,0,at)+self.clipboard+slice_segments(self.state.segments,at,self.state.length))
        block=Annotations(self.drawing_clipboard,self.marker_clipboard)
        state=Annotations.from_state(self.state).insert(at,size,block).apply(self.state)
        return self.commit('Coller les images',replace(state,segments=segs,audio_segments=compact(slice_window(self.state.audio,0,at)+((self.audio_clipboard or self.clipboard) if include_audio else (Segment(None,0,size),))+slice_segments(self.state.audio,at,self.state.length)),selection=(at,at+size),loop_range=None))

    @selected_tracks
    def append_media(self, items):
        if not items: return False
        for m in items:
            if Fraction(m['fps']) != self.fps: raise ValueError('Cadence incompatible.')
        self.media.update({m['id']:m for m in items})
        at=self.state.length
        segments=pad_to(self.state.segments,at)+tuple(Segment(m['id'] if m.get('has_video',True) else None,0,m['frames']) for m in items)
        return self.commit('Ajouter des médias',replace(self.state,segments=segments,audio_segments=pad_to(self.state.audio,at)+tuple(Segment(m['id'],0,m['frames']) for m in items),position=at,selection=None,loop_range=None))

    def add_sources_to_track(self, identity, keys, destination=None):
        if any(key not in self.media for key in keys): return False
        return self.insert_track_sources(identity,[self.media[key] for key in keys],destination)

    def add_library_sources(self, items, *, adopt_rate=False):
        if not items: return False
        rate = Fraction(items[0]['fps']) if adopt_rate else self.fps
        if any(Fraction(item['fps']) != rate or item['frames'] <= 0 for item in items): return False
        existing = set(self.state.source_keys)
        added = tuple(dict.fromkeys(item['id'] for item in items if item['id'] not in existing))
        if not added: return False
        baseline = self.signature(fps=rate) if adopt_rate and not self.dirty else None
        for item in items: self.media.setdefault(item['id'], item)
        self.fps = rate
        if baseline is not None: self.saved_signature = baseline
        return self.commit('Ajouter des médias', replace(self.state, retained_sources=self.state.retained_sources + added))

    def insert_track_sources(self,identity,items,destination=None,*,adopt_rate=False):
        tracks = self.state.tracks
        target = next((track for track in tracks if track.info.id == identity), None)
        if target is None or not items:
            return False
        at = target.length if destination is None else int(destination)
        if not 0 <= at <= self.state.length:
            return False
        rate=Fraction(items[0]['fps']) if adopt_rate else self.fps
        if any(Fraction(item.get('fps',rate))!=rate or item['frames']<=0 for item in items): return False
        baseline=self.signature(fps=rate) if adopt_rate and not self.dirty else None
        audio = tuple(Segment(item['id'], 0, item['frames']) for item in items)
        video = tuple(segment if item.get('has_video', True) else Segment(None, 0, segment.length)
                      for item,segment in zip(items,audio))
        updated = insert_track_media(target, at, video, audio)
        state = with_tracks(self.state, tuple(updated if t.info.id == identity else t for t in tracks))
        if len(tracks) == 1 and (state.drawings or state.frame_markers):
            extra = updated.length - target.length
            if extra:
                filled = sum(segment.length for segment in video) - extra
                state = Annotations.from_state(state).insert(at+filled,extra).apply(state)
        if not self.commit('Ajouter des médias', replace(state, position=at, selection=None, selected_clips=(), loop_range=None)): return False
        for item in items: self.media.setdefault(item['id'],item)
        self.select_track(identity)
        self.fps=rate
        if baseline is not None: self.saved_signature=baseline
        return True

    @selected_tracks
    def duplicate_range(self,start,end,destination=None):
        n=self.state.length
        if not 0<=start<end<=n: return False
        at=end if destination is None else self.snap_destination(max(0,min(int(destination),n)))
        def insert(segs):
            block=slice_window(segs,start,end); right=slice_segments(segs,at,n)
            block=(replace(block[0],cut_before=True),)+block[1:]
            if right: right=(replace(right[0],cut_before=True),)+right[1:]
            return compact(slice_window(segs,0,at)+block+right)
        annotations=Annotations.from_state(self.state)
        state=annotations.insert(at,end-start,annotations.slice(start,end,-start)).apply(self.state)
        return self.commit('Dupliquer le média',replace(state,segments=insert(self.state.segments),audio_segments=insert(self.state.audio),position=at,selection=(at,at+end-start),loop_range=None))

    @selected_tracks
    def move_range(self, start, end, destination, track='linked', leave_gap=False):
        n=self.state.length
        if track not in ('linked','video','audio'): raise ValueError('Piste invalide')
        start,end,destination=int(start),int(end),int(destination)
        if not 0<=start<end<=n or not 0<=destination<=n: return False
        destination=self.snap_destination(destination,track)
        if start<=destination<=end: return False
        at=destination-(end-start) if destination>end and not leave_gap else destination
        def remove(segments):
            left=slice_window(segments,0,start) if leave_gap else slice_segments(segments,0,start)
            return compact(left+((Segment(None,0,end-start),) if leave_gap else ())+slice_segments(segments,end,n))
        video_rest=remove(self.state.segments); audio_rest=remove(self.state.audio)
        targets=[video_rest,audio_rest] if track=='linked' else [audio_rest if track=='audio' else video_rest]
        remaining=n if leave_gap else n-(end-start)
        filled=min(end-start,*(empty_duration(pad_to(segments,remaining),at) for segments in targets))
        def move(segments,rest):
            block=slice_window(segments,start,end)
            return compact(slice_window(rest,0,at)+block+slice_segments(rest,at+filled,remaining))
        video=move(self.state.segments,video_rest) if track!='audio' else self.state.segments
        audio=move(self.state.audio,audio_rest) if track!='video' else self.state.audio
        length=max(sum(s.length for s in video),sum(s.length for s in audio))
        def pad(segs):
            missing=length-sum(s.length for s in segs)
            return compact(segs+((Segment(None,0,missing),) if missing else ()))
        video,audio=pad(video),pad(audio)
        state=self.state
        if track!='audio':
            annotations=Annotations.from_state(state)
            rest=annotations.remove(start,end,not leave_gap)
            if filled:
                rest=rest.insert(at+filled,end-start-filled).overlay(annotations.slice(start,end,at-start))
            else:
                rest=rest.insert(at,end-start,annotations.slice(start,end,-start))
            state=rest.apply(state)
        return self.commit('Déplacer '+{'linked':'vidéo et audio','video':'la vidéo','audio':'l’audio'}[track],replace(state,segments=video,audio_segments=audio,position=at,selection=None,loop_range=None))

    def snap_destination(self,frame,track='video'):
        frame=max(0,min(int(frame),self.state.length)); at=0
        active=self.active_track
        for seg in (active.audio if track=='audio' else active.segments):
            end=at+seg.length
            if at<frame<end and seg.media is not None:
                return at if frame-at<=end-frame else end
            at=end
        return frame

    @selected_tracks
    def split_at(self,frame,track='linked'):
        if not 0<frame<self.state.length: return False
        def split(segs):
            out=[]; at=0
            for seg in segs:
                if at<frame<at+seg.length:
                    offset=frame-at; out.extend((seg.sliced(0,offset),replace(seg.sliced(offset,seg.length),cut_before=True)))
                else: out.append(seg)
                at+=seg.length
            return tuple(out)
        return self.commit('Scinder',replace(self.state,segments=split(self.state.segments) if track!='audio' else self.state.segments,audio_segments=split(self.state.audio) if track!='video' else self.state.audio))

    def set_clip_flow_link(self, track_id, frame, link):
        tracks = list(self.state.tracks)
        for i, track in enumerate(tracks):
            if track.info.id != track_id:
                continue
            hit = clip_at(track.segments, frame)
            if not hit or hit[2].media is None or hit[2].flow_link == link:
                return False
            index, _, clip = hit
            segments = list(track.segments)
            segments[index] = replace(clip, flow_link=link)
            # Implicit audio must not retain a stale link after a later video edit.
            tracks[i] = replace(track, segments=tuple(segments), audio_segments=track.audio)
            return self.commit('Flow Production Tracking', with_tracks(self.state, tracks),
                               preserve_clip_selection=True)
        return False

    def reverse_clip(self,track_id,lane,frame,linked=True):
        if lane not in ('video','audio'): return False
        tracks=list(self.state.tracks)
        for i,target in enumerate(tracks):
            if target.info.id==track_id: break
        else: return False
        primary,other=(target.segments,target.audio) if lane=='video' else (target.audio,target.segments)
        hit=clip_at(primary,frame)
        if hit is None: return False
        index,at,clip=hit
        if clip.media is None: return False
        changed=primary[:index]+(replace(clip,reversed=not clip.reversed),)+primary[index+1:]
        if linked and other is primary:
            other=changed
        elif linked:
            stop=at+clip.length
            parts=slice_segments(other,at,stop)
            offset=0
            for part in parts:
                if part.media!=clip.media or part.reversed!=clip.reversed or part.source_frame(0)!=clip.source_frame(offset):
                    break
                offset+=part.length
            if offset==clip.length:
                # Cut flags mark the boundary BEFORE each segment in timeline order.
                cut_flags=[part.cut_before for part in parts]
                cut_flags=[cut_flags[0],*reversed(cut_flags[1:])]
                middle=tuple(replace(part,reversed=not part.reversed,cut_before=cut) for part,cut in zip(reversed(parts),cut_flags))
                other=slice_segments(other,0,at)+middle+slice_segments(other,stop,target.length)
        video,audio=(changed,other) if lane=='video' else (other,changed)
        tracks[i]=replace(target,segments=video,audio_segments=None if video==audio else audio)
        return self.commit('Inverser le média',with_tracks(self.state,tracks),preserve_clip_selection=True)

    @selected_tracks
    def mute_range(self,start,end,track):
        if track not in ('video','audio') or not 0<=start<end<=self.state.length: return False
        segs=self.state.segments if track=='video' else self.state.audio
        middle=slice_segments(segs,start,end); value=not all(s.muted for s in middle)
        changed=compact(slice_segments(segs,0,start)+tuple(replace(s,muted=value) for s in middle)+slice_segments(segs,end,self.state.length))
        fields={'segments':changed,'audio_segments':self.state.audio} if track=='video' else {'audio_segments':changed}
        return self.commit('Mute '+track,replace(self.state,**fields))

    def delete_track_range(self,start,end,track,linked=True):
        if track == 'audio': return self.delete_audio_range(start, end, track_ids=self.fragment_track_ids(start,end))
        target = self.active_track
        if track != 'video' or not 0 <= start < end <= self.state.length: return False
        picture = slice_segments(target.segments, start, end)
        removed = tuple(seg.media for seg in picture if seg.media is not None)
        if not removed: return False
        right = slice_segments(target.segments, end, target.video_length)
        video = compact(slice_segments(target.segments, 0, start) + right)
        if video and video[-1].media is None:
            video = video[:-1]
        audio = target.audio
        middle = slice_segments(audio, start, end)
        def silent(seg):
            return seg.media is None or self.media.get(seg.media, {}).get('has_audio') is False
        def source_spans(segments):
            return compact(tuple(Segment(seg.media, seg.start, seg.end, reversed=seg.reversed) for seg in segments))
        if linked and (all(silent(seg) for seg in middle) or source_spans(middle) == source_spans(picture)):
            tail = slice_segments(audio, end, target.audio_length)
            aligned = 0
            for sound, image in zip(source_spans(tail), source_spans(right)):
                if (sound.media != image.media or sound.reversed != image.reversed
                        or sound.media is not None and sound.source_frame(0) != image.source_frame(0)):
                    break
                aligned += min(sound.length, image.length)
                if sound.length != image.length: break
            independent = slice_segments(tail, aligned, target.audio_length)
            gap = (Segment(None, 0, end-start),) if independent else ()
            audio = compact(slice_segments(audio, 0, start) + slice_segments(tail, 0, aligned) + gap + independent)
            if audio and audio[-1].media is None: audio = audio[:-1]
        elif any(seg.media is not None and silent(seg) for seg in middle):
            cleared = tuple(Segment(None, 0, seg.length) if silent(seg) else seg for seg in middle)
            audio = compact(slice_segments(audio, 0, start) + cleared + slice_segments(audio, end, target.audio_length))
            if audio and audio[-1].media is None: audio = audio[:-1]
        if not video and all(silent(seg) for seg in audio): audio = ()
        info = replace(target.info, audio_expanded=True) if not video and audio else target.info
        edited = replace(target, info=info, segments=video, audio_segments=None if audio==video else audio)
        tracks = tuple(edited if t.info.id == target.info.id else t for t in self.state.tracks)
        if not edited.length and len(tracks) > 1:
            tracks = tuple(t for t in tracks if t.info.id != target.info.id)
        state = with_tracks(self.state, tracks)
        if len(self.state.tracks) == 1: state = Annotations.from_state(state).remove(start, end, ripple=True).apply(state)
        retained = tuple(dict.fromkeys((*state.retained_sources, *removed)))
        return self.commit('Supprimer la vidéo', replace(state, retained_sources=retained,
                           position=min(start, max(0, state.length-1)), selection=None, loop_range=None))

    @selected_tracks
    def delete_audio_range(self, start, end):
        if not 0 <= start < end <= self.state.length: return False
        audio = self.state.audio
        changed = compact(slice_segments(audio, 0, start) + (Segment(None, 0, end-start),) + slice_segments(audio, end, self.state.length))
        return self.commit('Supprimer audio', replace(self.state, audio_segments=changed, position=start, selection=None, loop_range=None))

    @selected_tracks
    def delete_ranges(self,ranges,label='Retirer la sélection du montage'):
        ranges=sorted((max(0,a),min(self.state.length,b)) for a,b in ranges if b>a)
        if not ranges: return False
        def keep(segs):
            out=(); at=0
            for a,b in ranges:
                if a>at: out+=slice_segments(segs,at,a)
                at=max(at,b)
            return compact(out+slice_segments(segs,at,self.state.length))
        video=keep(self.state.segments); audio=keep(self.state.audio)
        length=max(sum(s.length for s in video),sum(s.length for s in audio))
        annotations=Annotations.from_state(self.state)
        merged=[]
        for a,b in ranges:
            if merged and a<=merged[-1][1]: merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
            else: merged.append((a,b))
        for a,b in reversed(merged): annotations=annotations.remove(a,b,True)
        return self.commit(label,replace(annotations.apply(self.state),segments=video,audio_segments=audio,position=min(ranges[0][0],max(0,length-1)),selection=None,loop_range=None))

    def remove_media(self,key): return self.remove_media_keys([key])
    @selected_tracks
    def remove_media_keys(self,keys):
        keys=set(keys)
        retained=tuple(key for key in self.state.retained_sources if key not in keys)
        if not any(seg.media in keys for seg in self.state.all_segments):
            return self.commit('Retirer le média du montage',replace(self.state,retained_sources=retained))
        annotations=Annotations.from_state(self.state); at=0; removed=[]
        for seg in self.state.segments:
            if seg.media in keys: removed.append((at,at+seg.length))
            at+=seg.length
        for a,b in reversed(removed): annotations=annotations.remove(a,b,True)
        video=tuple(s for s in self.state.segments if s.media not in keys)
        audio=tuple(s for s in self.state.audio if s.media not in keys)
        n=max(sum(s.length for s in video),sum(s.length for s in audio))
        def pad(segs):
            missing=n-sum(s.length for s in segs)
            return segs+((Segment(None,0,missing),) if missing else ())
        return self.commit('Retirer le média du montage',replace(annotations.apply(self.state),retained_sources=retained,segments=pad(video),audio_segments=pad(audio),position=min(self.state.position,max(0,n-1)),selection=None,loop_range=None))

    @selected_tracks
    def insert_gap(self,frames):
        frames=int(frames)
        if frames<=0: return False
        at=self.snap_destination(self.state.position); n=self.state.length
        def insert(segs): return compact(slice_window(segs,0,at)+(Segment(None,0,frames),)+slice_segments(segs,at,n))
        state=Annotations.from_state(self.state).insert(at,frames).apply(self.state)
        return self.commit('Insérer un vide',replace(state,segments=insert(self.state.segments),audio_segments=insert(self.state.audio),position=at,selection=(at,at+frames),loop_range=None))

    def move_drawings(self,start,end,destination,*,follow_selection=True):
        keys=relocate_keys(self.state.drawings,start,end,destination,self.state.length)
        if keys==self.state.drawings: return False
        at=max(0,min(destination,self.state.length-(end-start)))
        selection=self.state.selection
        if follow_selection and selection==(start,end):
            selection=(at,at+end-start)
        return self.commit('Déplacer les clés de dessin',replace(self.state,drawings=keys,position=at,selection=selection))

    def resize_drawing(self,start,new_start,new_end,*,follow_selection=True):
        keys=resize_key(self.state.drawings,start,new_start,new_end,self.state.length)
        if keys==self.state.drawings: return False
        selection=self.state.selection
        if follow_selection and selection and selection[0]==start:
            index=bisect_left(self.state.drawings,start,key=lambda key:key.start)
            if selection[1]==self.state.drawings[index].end:
                selection=(keys[index].start,keys[index].end)
        return self.commit('Redimensionner la plage de dessin',replace(self.state,drawings=keys,selection=selection))

    def delete_drawings(self,start,end):
        return self.commit('Supprimer la plage de dessin',replace(self.state,drawings=remove_key_range(self.state.drawings,start,end)))

    def copy_drawings(self,start,end):
        if not 0<=start<end<=self.state.length: return False
        keys=slice_keys(self.state.drawings,start,end,-start)
        if not keys: return False
        self.clear_clipboard()
        self.drawing_clipboard=keys; self.drawing_clipboard_length=end-start
        return True

    def cut_drawings(self,start,end):
        if not self.copy_drawings(start,end): return False
        return self.commit('Couper les dessins',replace(self.state,drawings=remove_key_range(self.state.drawings,start,end)))

    def paste_drawings(self,at):
        if not self.drawing_clipboard or not 0<=at<=self.state.length-self.drawing_clipboard_length: return False
        from drawing import put_key
        keys=self.state.drawings
        for key in self.drawing_clipboard: keys=put_key(keys,replace(key,start=key.start+at,end=key.end+at))
        return self.commit('Coller les dessins',replace(self.state,drawings=keys,position=at,selection=(at,at+self.drawing_clipboard_length),loop_range=None))

    def exposure(self, value=None, *, enabled=True):
        selected = {track.info.id for track in self.editable_tracks()}
        saved = dict(self.state.bypassed_exposures)
        tracks = []
        for track in self.state.tracks:
            identity = track.info.id
            if identity in selected:
                if enabled:
                    previous = saved.pop(identity, track.exposure)
                    applied = previous if value is None else round(float(value), 2)
                else:
                    saved.setdefault(identity, track.exposure)
                    applied = 0.
                track = replace(track, exposure=applied)
            tracks.append(track)
        state = with_tracks(self.state, tracks)
        return self.commit('Régler l’exposition', replace(state, bypassed_exposures=tuple(sorted(saved.items()))))

    def to_data(self, all_media=False):
        used=set(self.state.source_keys)
        return {'format':'cadence-studio','version':self.format_version(all_media=all_media),'fps':str(self.fps),'media':[m for k,m in self.media.items() if all_media or k in used],'state':asdict(self.state,dict_factory=project_fields),'comparison':self.review,'drawing_transfer_id':self.drawing_transfer_id}

    def format_version(self,*,all_media=False):
        return project_version(self.state,self.media,self.review,all_media=all_media)

    def save(self, path):
        from project_io import write_project
        data = self.to_data()
        target = Path(path)
        write_project(target, data)
        self.project_path = str(target)
        self.saved_signature = self.signature()

    @classmethod
    def load(cls, path):
        from project_io import PROJECT_BYTES, read_json
        data = read_json(path, PROJECT_BYTES, 'Fichier de projet trop volumineux.')
        return cls.from_data(data,str(path))

    @classmethod
    def from_data(cls, data, project_path=None, *, legacy_session=False):
        if data.get('format') != 'cadence-studio' or data.get('version') not in range(1,26):
            raise ValueError('Ce fichier n’est pas un projet Cadence compatible.')
        doc = cls(Fraction(data['fps']))
        identity=data.get('drawing_transfer_id')
        if isinstance(identity,str) and len(identity)==32:
            try: doc.drawing_transfer_id=uuid.UUID(identity).hex
            except ValueError: pass
        doc.review = data.get('comparison',{}) if isinstance(data.get('comparison',{}),dict) else {}
        references=doc.review.get('references',[])
        if not isinstance(references,list) or any(not isinstance(entry,dict) or not isinstance(entry.get('path'),str) for entry in references):
            raise ValueError('Liste de références invalide.')
        if not 1 <= doc.fps <= 240: raise ValueError('Cadence de projet non prise en charge.')
        doc.media = {m['id']:m for m in data['media']}
        from cadence_change import settings
        for media in doc.media.values():
            if 'cadence' in media: media['cadence']=settings(media['cadence'])
        st = data['state']
        retained = st.get('retained_sources', ())
        if not isinstance(retained, (list, tuple)) or any(not isinstance(key, str) or key not in doc.media for key in retained):
            raise ValueError('Liste de médias invalide.')
        extra=st.get('extra_tracks',())
        if (not isinstance(extra,(list,tuple)) or len(extra)>MAX_MEDIA_TRACKS-2 or
                (extra and (data['version']<24 or st.get('second_track') is None))):
            raise ValueError('Nombre de pistes média invalide.')

        def info(value,default):
            if value is None: return default
            if not isinstance(value,dict) or set(value)-{'id','name','audio_expanded','audio_enabled'}: raise ValueError('Piste média invalide.')
            result=TrackInfo(**value)
            if not isinstance(result.id,str) or not 1<=len(result.id)<=64 or not isinstance(result.name,str) or not 1<=len(result.name)<=80 or type(result.audio_expanded) is not bool or type(result.audio_enabled) is not bool:
                raise ValueError('Piste média invalide.')
            if result.name in ('Média 1','Média 2'): result=replace(result,name=result.name.replace('Média','Piste'))
            return result

        # Early formats stored the first track directly on State.
        values=(st,st['second_track'],*extra) if st.get('second_track') is not None else (st,)
        tracks=[]
        for index,value in enumerate(values,1):
            if (not isinstance(value,dict) or not isinstance(value.get('segments'),(tuple,list)) or
                    (index>1 and set(value)-{'info','segments','audio_segments','exposure','flip_h','flip_v'})):
                raise ValueError('Piste média invalide.')
            metadata=info(value.get('track_info' if index==1 else 'info'),TrackInfo(f'media-{index}',f'Piste {index}'))
            if any(t.info.id==metadata.id for t in tracks):
                raise ValueError('Piste média invalide.')
            track=MediaTrack(metadata,
                tuple(Segment(**s) for s in value['segments']),
                tuple(Segment(**s) for s in value['audio_segments']) if value.get('audio_segments') is not None else None,
                float(value.get('exposure',0)),bool(value.get('flip_h',False)),bool(value.get('flip_v',False)))
            if not -10<=track.exposure<=10: raise ValueError('Exposition invalide.')
            if data['version']<22 and track.audio_length!=track.video_length:
                raise ValueError('Durées audio et vidéo incohérentes.')
            if track.audio_segments is None and any(seg.flow_link for seg in track.segments):
                track = replace(track, audio_segments=tuple(replace(seg, flow_link='') for seg in track.segments))
            tracks.append(track)
        has_links = any(seg.flow_link for track in tracks for seg in track.segments)
        if has_links != (data['version'] == 25) or any(
                seg.flow_link for track in tracks for seg in (track.audio_segments or ())):
            raise ValueError('Lien Flow incompatible avec le projet.')
        state=with_tracks(State(),tracks)
        # 2.0.17 wrote valid curves with an older version only in automatic session snapshots.
        supports_warp = data['version'] >= 23 or (legacy_session and 11 <= data['version'] <= 22)
        for seg in state.all_segments:
            if seg.media is None:
                if not 0<=seg.start<seg.end: raise ValueError('Vide invalide.')
                continue
            if seg.media not in doc.media or not 0 <= seg.start < seg.end <= doc.media[seg.media]['frames']:
                raise ValueError('Plage de média invalide dans le projet.')
            if seg.warp and (not supports_warp or any(max(x,y) >= doc.media[seg.media]['frames'] for x,y,_ in seg.warp)):
                raise ValueError('Courbe temporelle invalide.')
        length = state.length
        sel = st.get('selection')
        if sel and not 0 <= sel[0] < sel[1] <= length: sel = None
        loop = st.get('loop_range')
        if loop and not 0 <= loop[0] < loop[1] <= length: loop = None
        markers=st.get('frame_markers',[])
        if not isinstance(markers,(list,tuple)) or any(type(f) is not int or not 0<=f<length for f in markers): raise ValueError('Marqueurs invalides.')
        doc.state = replace(state, position=max(0,min(int(st.get('position',0)),length)),
                            selection=tuple(sel) if sel else None, loop_range=tuple(loop) if loop else None,
                            drawings=load_keys(st.get('drawings',[])), frame_markers=tuple(sorted(set(markers))))
        names=st.get('marker_names',())
        frames=set(markers)
        if not isinstance(names,(tuple,list)) or any(not isinstance(item,(tuple,list)) or len(item)!=2 or type(item[0]) is not int or item[0] not in frames or not isinstance(item[1],str) or not item[1].strip() for item in names):
            raise ValueError('Marqueurs invalides.')
        if names:
            doc.state=replace(doc.state,marker_names=tuple(sorted(dict(names).items())))
        notes = st.get('marker_notes', ())
        if not isinstance(notes,(list,tuple)) or any(
                not isinstance(note,(list,tuple)) or len(note)!=3 or type(note[0]) is not int
                or type(note[1]) is not int or note[0] not in frames or not 1<=note[1]<=length-note[0]
                or not isinstance(note[2],str) for note in notes):
            raise ValueError('Commentaires de marqueurs invalides.')
        if notes:
            if len({f for f,_,_ in notes})!=len(notes):
                raise ValueError('Commentaires de marqueurs invalides.')
            doc.state=replace(doc.state,marker_notes=tuple(sorted(tuple(n) for n in notes)))
        formats=st.get('marker_styles',())
        if formats:
            from review_format import style_runs
            text_by_frame={f:text for f,_,text in notes}
            parsed={}
            if not isinstance(formats,(list,tuple)):
                raise ValueError('Commentaires de marqueurs invalides.')
            for item in formats:
                if (not isinstance(item,(list,tuple)) or len(item)!=2 or type(item[0]) is not int
                        or item[0] not in text_by_frame or item[0] in parsed):
                    raise ValueError('Commentaires de marqueurs invalides.')
                parsed[item[0]]=style_runs(item[1],text_by_frame[item[0]])
            doc.state=replace(doc.state,marker_styles=tuple(sorted((f,runs) for f,runs in parsed.items() if runs)))
        ids={t.info.id for t in doc.state.tracks}
        gamma = st.get('gamma', 0.)
        enabled = st.get('gamma_enabled', True)
        bypassed = st.get('bypassed_exposures', ())
        if type(gamma) not in (int,float) or not -10 <= gamma <= 10 or type(enabled) is not bool:
            raise ValueError('Gamma invalide.')
        visible = {t.info.id:t.exposure for t in doc.state.tracks}
        saved = {}
        if not isinstance(bypassed, (tuple,list)):
            raise ValueError('Exposition invalide.')
        for item in bypassed:
            if (not isinstance(item, (tuple,list)) or len(item)!=2 or not isinstance(item[0],str)
                    or item[0] not in ids or item[0] in saved or visible[item[0]] != 0
                    or type(item[1]) not in (int,float) or not -10 <= item[1] <= 10):
                raise ValueError('Exposition invalide.')
            saved[item[0]] = float(item[1])
        doc.state = replace(doc.state, retained_sources=tuple(dict.fromkeys(retained)), gamma=float(gamma), gamma_enabled=enabled, bypassed_exposures=tuple(sorted(saved.items())))
        clips=st.get('selected_clips') or ()
        if doc.state.selection and isinstance(clips,(list,tuple)):
            valid=tuple((key,a,b) for v in clips if isinstance(v,(list,tuple)) and len(v)==3
                        for key,a,b in [v] if isinstance(key,str) and key in ids and type(a) is int and type(b) is int and 0<=a<b<=length)
            if valid:
                doc.state=replace(doc.state,selected_clips=valid)
                doc.selected_track_ids=tuple(t.info.id for t in doc.state.tracks if any(key==t.info.id for key,a,b in valid))
                doc.active_track_id=doc.selected_track_ids[0]

        doc.normalize_tracks()
        doc.project_path = project_path
        doc.saved_signature = doc.signature()
        return doc


class TimelinePCM:
    """Exact global sample boundaries; rescale sub-sample rounding at each edit."""
    MAX_OPEN = 4

    def __init__(self, segments, media, fps):
        from threading import Lock
        import numpy as np
        self.np = np
        self.fps = fps
        self._files = {}
        self._lock = Lock()
        self._closed = False
        self.regions = []
        at = 0
        for seg in segments:
            if seg.media is None or seg.muted:
                at+=seg.length
                continue
            a,b = sample_at(at,fps),sample_at(at+seg.length,fps)
            sa,sb = sample_at(seg.start,fps),sample_at(seg.end,fps)
            self.regions.append((a,b,media[seg.media]['audio'],sa,sb,seg.reversed))
            at += seg.length
        self.samples = sample_at(at,fps)
        self.starts = tuple(region[0] for region in self.regions)
        self.ends = tuple(region[1] for region in self.regions)

    def _read_samples(self,path,first,count):
        # A decoder may still be filling the sparse PCM. Never read ahead into
        # its silent suffix, or map entire files for tracks with hundreds of clips.
        with self._lock:
            if self._closed:
                return b''
            stream = self._files.pop(path,None)
            if stream is None:
                if len(self._files) >= self.MAX_OPEN:
                    self._files.pop(next(iter(self._files))).close()
                stream = open(path,'rb',buffering=0)
            self._files[path] = stream
            stream.seek(first*SAMPLE_BYTES)
            return stream.read(count*SAMPLE_BYTES)

    def read(self,start,count):
        np = self.np
        count = max(0,min(count,self.samples-start))
        out = np.zeros((count,2),dtype='<i2')
        first=bisect_right(self.ends,start); last=bisect_left(self.starts,start+count)
        for index in range(first,last):
            a,b,path,sa,sb,backwards=self.regions[index]
            l,r = max(a,start),min(b,start+count)
            if r <= l: continue
            target = out[l-start:r-start]
            if backwards: target=target[::-1]
            offset = b-r if backwards else l-a
            # Spans differ by at most one rounding sample. floor(i*(n±1)/n)
            # is i for +1 and max(0,i-1) for -1. Avoid overflow on long clips.
            shorter = sb-sa < b-a
            first = sa + (offset-1 if shorter and offset else offset)
            repeat = shorter and offset==0
            if first<0:
                target=target[-first+int(repeat):]
                first=0
                repeat=False
            if not len(target): continue
            needed = max(1,len(target)-int(repeat))
            raw = self._read_samples(path,first,needed)
            frames = len(raw)//SAMPLE_BYTES
            if not frames: continue
            data = np.frombuffer(raw,'<i2',frames*CHANNELS).reshape(-1,CHANNELS)
            if repeat:
                target[0]=data[0]
                target=target[1:]
            copied = min(frames,len(target))
            target[:copied]=data[:copied]
        return out.tobytes()

    def close(self):
        with self._lock:
            self._closed = True
            for stream in self._files.values():
                stream.close()
            self._files.clear()
