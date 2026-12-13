# SPDX-License-Identifier: GPL-3.0-only
"""Incremental, pitch-preserving playback of a bounded stereo PCM interval."""
import math
from fractions import Fraction

import av
import numpy as np

from model import RATE, SAMPLE_BYTES


class _QuarterSpeed:
    """Pitch-synchronous speech, stochastic frication and phase-locked polyphony."""
    hop = 256
    size = 4 * hop
    window = np.hanning(size + 1)[:-1, None]
    root_window = np.sqrt(window)
    # Analyse the useful range of speaking and singing voices, including low bass.
    decimation = 4
    min_lag = RATE // (550 * decimation)
    max_lag = RATE // (42 * decimation)
    margin = max_lag * decimation + size
    music_window = np.hanning(8193)[:-1, None]
    music_fade = np.hanning(2 * size + 1)[:-1, None]
    music_bins = np.arange(len(music_window)//2 + 1)
    music_advance = np.exp(2j * np.pi * music_bins * (size//4) / len(music_window))
    music_angles = np.angle(music_advance)

    def __init__(self, start):
        self.buffer = np.empty((0, 2))
        self.first = int(start)
        self.frame_start = -3 * self.hop
        self.previous_source = None
        self.previous_grain = None
        self.overlap = np.zeros((self.size, 2))
        self.noise = np.random.default_rng(8631)
        self.music_previous = None
        self.music_phase = None
        self.music_tail = np.zeros((self.size, 2))
        self.music_gain = np.zeros(2)
        self.music_mid_side = False
        self.peak_pending = None
        self.peak_gain = 1.

    def _context(self, stream, center, radius):
        lo = center - radius
        hi = center + radius + 1
        while stream.cursor < min(hi, stream.end):
            block = stream._source_block()
            if block:
                samples = np.frombuffer(block, '<i2').reshape(-1, 2)
                self.buffer = np.concatenate((self.buffer, samples))
        # A symmetric extension provides context for sub-window selections.
        # Its endpoints always belong to this selection / non-silent passage.
        start = int(stream.start)
        end = stream.end
        if lo < start or hi > end:
            length = end - start
            if length == 1:
                return np.broadcast_to(self.buffer[0], (hi - lo, 2))
            period = 2 * (length - 1)
            indices = np.arange(lo - start, hi - start) % period
            indices = np.minimum(indices, period - indices) + start
            return self.buffer[indices - self.first]
        retain_from = center - len(self.music_window)//2 - self.size
        if retain_from - self.first >= stream.block_size:
            self.buffer = self.buffer[retain_from - self.first:]
            self.first = retain_from
        return self.buffer[lo - self.first:hi - self.first]

    @staticmethod
    def _match(region, ref):
        sums = np.r_[0., np.cumsum(region)]
        squares = np.r_[0., np.cumsum(region * region)]
        n = len(ref)
        energies = squares[n:] - squares[:-n] - (sums[n:] - sums[:-n])**2 / n
        return np.correlate(region, ref) / np.sqrt(np.maximum(1., energies))

    @staticmethod
    def _peak_fraction(scores, index):
        a, b, c = scores[index-1:index+2]
        curvature = a - 2*b + c
        return .5 * (a-c) / curvature if curvature else 0.

    def _period(self, context):
        # Normalized autocorrelation at 12 kHz. Choosing the first strong local
        # maximum avoids jumping to a multiple of the glottal period.
        samples = context[:-1].reshape(-1, self.decimation).mean(axis=1)
        half = self.size // (2 * self.decimation)
        radius = self.max_lag
        middle = len(samples) // 2
        ref = samples[middle-half:middle+half]
        region = samples[middle-half-radius:middle+half-self.min_lag]
        ref = ref - ref.mean()
        power = np.dot(ref, ref)
        if power < 1:
            return 0., 1.
        corr = self._match(region, ref)[::-1] / np.sqrt(power)
        peaks = np.flatnonzero((corr[1:-1] >= corr[:-2]) & (corr[1:-1] > corr[2:])) + 1
        if not len(peaks):
            return 0., 0.
        best = corr[peaks].max()
        if best <= 0.:
            return 0., 0.
        peak = peaks[np.flatnonzero(corr[peaks] >= .92 * best)[0]]
        lag = self.min_lag + peak + self._peak_fraction(corr, peak)
        return lag * self.decimation, corr[peak]

    def _grain(self, stream, center):
        context = self._context(stream, center, self.margin)
        mid = self.margin
        half = self.size // 2
        natural = context[mid-half:mid+half]
        # Mid or side supplies one alignment for both channels, including
        # anti-phase dialogue and harmonics present only in one microphone.
        centered = natural - natural.mean(axis=0)
        sign = 1 if np.dot(centered[:, 0], centered[:, 1]) >= 0 else -1
        guide = context[:, 0] + sign * context[:, 1]
        period, correlation = self._period(guide)
        voiced = float(np.clip((correlation - .38) / .40, 0., 1.))
        offset = 0
        if period and voiced and self.previous_grain is not None:
            continuation = self.previous_source + self.hop - center
            turns = round(continuation / period)
            offset = continuation - turns * period
            if turns:
                # Refine the chosen epoch on the actual waveform. At a glide a
                # period measured one grain ago already has a different length.
                search = max(3, round(.16 * period))
                previous = self.previous_grain[self.hop:]
                ref = previous[:, 0] + sign * previous[:, 1]
                ref = ref - ref.mean()
                left = mid + round(offset) - half - search
                region = guide[left:left + len(ref) + 2 * search]
                scores = self._match(region, ref)
                index = int(scores.argmax())
                offset = round(offset) + index - search
                if 0 < index < len(scores) - 1:
                    offset += self._peak_fraction(scores, index)
        left = mid + math.floor(offset) - half
        fraction = offset - math.floor(offset)
        grain = ((1.-fraction)*context[left:left+self.size]
                 + fraction*context[left+1:left+1+self.size])
        self.previous_source = center + offset
        self.previous_grain = grain
        result = .5 * self.window * grain
        if voiced < 1.:
            # Repeating the same short piece of aspiration creates a comb of
            # audible pitches. Keep its local spectrum and stereo phase difference,
            # and supply fresh excitation at each output time.
            dc = natural.mean(axis=0)
            spectrum = np.fft.rfft((natural - dc) * self.root_window, axis=0)
            rotation = np.exp(2j * np.pi * self.noise.random((len(spectrum), 1)))
            rotation[[0, -1]] = 1.
            noise = np.fft.irfft(spectrum * rotation, n=self.size, axis=0)
            result = (voiced * (result - .5*self.window*dc)
                      + np.sqrt(1.-voiced**2) * self.root_window * noise
                      + .5*self.window*dc)
        return result

    @staticmethod
    def _multiple_notes(power, peaks):
        # A stable harmonic series belongs to a single voice. A chord has
        # narrow lines which cannot all fit multiples of a common voice pitch.
        if not 3 <= len(peaks) <= 48:
            return False
        near = np.zeros(len(power), bool)
        for offset in range(-2, 3):
            near[np.clip(peaks + offset, 0, len(power)-1)] = True
        if power[near].sum() < .96*power.sum():
            return False
        frequencies = peaks * RATE / (2*(len(power)-1))
        fundamentals = frequencies[0] / np.arange(1, int(frequencies[0]/55) + 1)
        if not len(fundamentals):
            return False
        orders = frequencies[:, None] / fundamentals
        on_series = abs(orders - np.round(orders)) < (.10 + 3./fundamentals)
        return (power[peaks] @ on_series).max() < .88*power[peaks].sum()

    def _music_block(self, stream, output_start):
        # The long window resolves sustained concurrent notes independently.
        # A shorter synthesis window blends them into the time-domain stream.
        radius = len(self.music_window)//2
        center = int(stream.start) + (output_start + self.size)//4
        samples = self._context(stream, center, radius)[:-1]
        stereo = np.fft.rfft(samples*self.music_window, axis=0)
        middle_side = np.column_stack((stereo[:,0]+stereo[:,1], stereo[:,0]-stereo[:,1]))*.5
        if not self.music_gain.any():
            # Use the basis which separates the sources: individual panned notes
            # stay in their channels, centred dialogue separates from a wide bed.
            basis = (2*np.minimum(abs(middle_side[:,0])**2, abs(middle_side[:,1])**2).sum()
                     < np.minimum(abs(stereo[:,0])**2, abs(stereo[:,1])**2).sum())
            if basis != self.music_mid_side:
                self.music_previous = None
                self.music_mid_side = basis
        spec = middle_side if self.music_mid_side else stereo
        power = spec.real**2 + spec.imag**2
        frame = np.zeros((2*self.size, 2))
        target = np.zeros(2)
        if self.music_previous is not None:
            for ch in range(2):
                p = power[:,ch]
                peaks = np.flatnonzero((p[1:-1] > p[:-2]) & (p[1:-1] >= p[2:])
                                       & (p[1:-1] > p.max()*.004)) + 1
                if self._multiple_notes(p, peaks):
                    target[ch] = 1.
                if target[ch] or self.music_gain[ch]:
                    phase = np.angle(spec[:,ch])
                    error = np.angle(spec[:,ch] * self.music_previous[:,ch].conj() * self.music_advance.conj())
                    propagated = self.music_phase[:,ch] + 4*(self.music_angles + error)
                    if len(peaks):
                        boundaries = (peaks[1:] + peaks[:-1]) // 2
                        nearest = peaks[np.searchsorted(boundaries, self.music_bins)]
                        rotation = (propagated-phase)[nearest]
                    else:
                        rotation = propagated - phase
                    processed = np.fft.irfft(spec[:,ch]*np.exp(1j*rotation))
                    span = slice(radius-self.size, radius+self.size)
                    frame[:,ch] = processed[span] / self.music_window[span,0]
                    self.music_phase[:,ch] = phase + rotation
                else:
                    self.music_phase[:,ch] = np.angle(spec[:,ch])
        else:
            self.music_phase = np.angle(spec)
        self.music_previous = spec
        synth = self.music_tail + frame[:self.size] * self.music_fade[:self.size]
        self.music_tail = frame[self.size:] * self.music_fade[self.size:]
        gain = self.music_gain + np.clip(target-self.music_gain, -.2, .2)
        weight = np.linspace(self.music_gain, gain, self.size, endpoint=False)
        self.music_gain = gain
        return synth, weight

    def _render_block(self, stream):
        while True:
            center = int(stream.start) + (self.frame_start + self.size // 2) // 4
            self.overlap += self._grain(stream, center)
            output = self.overlap[:self.hop].copy()
            self.overlap[:-self.hop] = self.overlap[self.hop:]
            self.overlap[-self.hop:] = 0.
            self.frame_start += self.hop
            if self.frame_start > 0:
                pos = self.frame_start - self.hop
                begin = pos % self.size
                if begin == 0:
                    self.music, self.weight = self._music_block(stream, pos)
                sl = slice(begin, begin+self.hop)
                weight = self.weight[sl]
                if np.any(weight):
                    if self.music_mid_side:
                        mid = (output[:,0]+output[:,1])*.5
                        side = (output[:,0]-output[:,1])*.5
                        mix = np.column_stack((mid, side))*(1-weight) + self.music[sl]*weight
                        output = np.column_stack((mix[:,0]+mix[:,1], mix[:,0]-mix[:,1]))
                    else:
                        output = output*(1-weight) + self.music[sl]*weight
                return output

    @staticmethod
    def _safe_gain(block):
        peak = np.max(np.abs(block), initial=0.)
        return min(1., 32766. / max(1., peak))

    def next_block(self, stream):
        # Anticipate one hop so a reconstructed peak can be attenuated smoothly
        # in both channels without shifting the output or reading past the cut.
        if self.peak_pending is None:
            self.peak_pending = self._render_block(stream)
        current = self.peak_pending
        start = self.frame_start - self.hop
        length = math.ceil((stream.end - stream.start) / stream.speed)
        next_gain = 1.
        if start + self.hop < length:
            self.peak_pending = self._render_block(stream)
            # Reading ahead can locate the silence which ends this passage.
            length = math.ceil((stream.end - stream.start) / stream.speed)
            remaining = max(0, length - start - self.hop)
            next_gain = self._safe_gain(self.peak_pending[:remaining])
        current = current[:length - start]
        current_gain = self._safe_gain(current)
        first = min(self.peak_gain, current_gain)
        last = min(current_gain, next_gain, first + .1)
        if first < 1. or last < 1.:
            fade = .5 - .5 * np.cos(np.pi * np.arange(len(current)) / self.hop)
            current = current * (first + (last - first) * fade[:, None])
        self.peak_gain = last
        return np.rint(current).astype('<i2').tobytes()


class TempoStream:
    block_size = 2048
    silence_frames = RATE // 200

    def __init__(self, pcm, start, end, speed):
        self.pcm = pcm
        self.start = start
        self.cursor = int(start)
        self.end = end
        self.speed = speed
        self.output_frames = 0
        self.input_frames = 0
        self.extension = b''
        self.pending = memoryview(b'')
        self.head = self._lookahead()
        first = np.frombuffer(self.head, dtype='<u4')
        # A long pause and the following attack have exact timeline positions.
        # Treating the pause separately prevents atempo from moving the attack
        # into its silent analysis window. A zero crossing stays inside the sound.
        self.silent = not np.any(first[:self.silence_frames])
        if self.silent:
            return
        if speed == .25:
            self.quarter = _QuarterSpeed(start)
            return
        self.graph = av.filter.Graph()
        self.graph.threads = 1
        self.source = self.graph.add_abuffer(sample_rate=RATE, format='s16', layout='stereo',
                                             time_base=Fraction(1, RATE))
        # Each overlap-add stage works between half and double speed.
        factors = (2., 2.) if speed == 4. else (speed,)
        filters = [self.graph.add('atempo', str(factor)) for factor in factors]
        self.sink = self.graph.add('abuffersink')
        self.graph.link_nodes(self.source, *filters, self.sink)
        self.graph.configure()

    def _lookahead(self):
        # Inspect the start of the next block so a pause straddling a block
        # boundary is classified the same way as one inside a block.
        count = min(self.block_size + self.silence_frames - 1, self.end - self.cursor)
        return self.pcm.read(self.cursor, count)

    def _source_block(self):
        data = self.head or self._lookahead()
        self.head = b''
        stereo = np.frombuffer(data, dtype='<u4')
        if self.silent:
            audible = np.flatnonzero(stereo)
            if audible.size:
                self.end = self.cursor + int(audible[0])
        else:
            quiet = stereo == 0
            bounds = np.flatnonzero(np.diff(quiet, prepend=False, append=False)).reshape(-1, 2)
            pauses = bounds[bounds[:, 1] - bounds[:, 0] >= self.silence_frames]
            if len(pauses):
                self.end = self.cursor + int(pauses[0, 0])
        count = min(self.block_size, self.end - self.cursor)
        self.cursor += count
        return data[:count * SAMPLE_BYTES]

    def _feed(self):
        data = self._source_block() if self.cursor < self.end else b''
        if not data:
            # atempo needs lookahead even for a selection shorter than its window.
            # Mirror the selected tail so it has context up to the exact output
            # boundary, without reading the next clip or inserting silence.
            if not self.extension:
                tail_start = max(int(self.start), self.end - self.block_size)
                tail = np.frombuffer(self.pcm.read(tail_start, self.end - tail_start),
                                     dtype='<i2').reshape(-1, 2)
                cycle = np.concatenate((tail[-2::-1], tail[1:])).tobytes() if len(tail) > 1 else tail.tobytes()
                self.extension = cycle * max(1, self.block_size * SAMPLE_BYTES // len(cycle))
            data = self.extension
        count = len(data) // SAMPLE_BYTES
        frame = av.AudioFrame('s16', 'stereo', count)
        frame.planes[0].update(data)
        frame.sample_rate = RATE
        frame.pts = self.input_frames
        self.input_frames += count
        self.source.push(frame)

    def read(self, count):
        if self.silent:
            target = min(self.end, self.start + (self.output_frames + count) * self.speed)
            while self.cursor < target and self.cursor < self.end:
                self._source_block()
            available = math.ceil((self.end - self.start) / self.speed) - self.output_frames
            take = min(count, available)
            self.output_frames += take
            return bytes(take * SAMPLE_BYTES)
        chunks = []
        while count and self.output_frames < math.ceil((self.end - self.start) / self.speed):
            if not self.pending:
                if self.speed == .25:
                    self.pending = memoryview(self.quarter.next_block(self))
                else:
                    try:
                        frame = self.sink.pull()
                    except av.error.BlockingIOError:
                        self._feed()
                        continue
                    self.pending = memoryview(frame.planes[0])[:frame.samples * SAMPLE_BYTES]
            available = math.ceil((self.end - self.start) / self.speed) - self.output_frames
            take = min(count, available, len(self.pending) // SAMPLE_BYTES)
            chunks.append(self.pending[:take * SAMPLE_BYTES])
            self.pending = self.pending[take * SAMPLE_BYTES:]
            self.output_frames += take
            count -= take
        return b''.join(chunks)
