import pytest
import numpy as np
from hpg_core.transition_renderer import _align_beat_phase
from hpg_core.downbeat import validate_beatgrid_windows
from hpg_core.set_timeline import _calculate_timeline_entries
from hpg_core.models import Track
from hpg_core.playlist_results import TransitionPlan

@pytest.mark.parametrize('offset', [.0005, .001, .0015, .002, .006, -.0005, -.002, -.006])
def test_strict_alignment_keeps_nominal_cue(offset):
    sr=10000; lead=2*sr
    b=np.zeros((8*sr,2)); b[lead]=1
    a=np.zeros_like(b)
    result=_align_beat_phase(a,b,120,sr,0,offset,lead,True,preserve_cue=True)
    assert result[0,0]==1

def test_beatgrid_duplicate_overlapping_windows_not_independent(monkeypatch):
    monkeypatch.setattr('hpg_core.downbeat._beat_phase_from_fold', lambda *_: (0.,.9))
    audio=np.ones(16000)
    r=validate_beatgrid_windows([(0,audio),(0,audio),(1,audio)],8000,120,anchor=0)
    assert r.status=='unverifiable'
    assert r.windows_checked==1

def _track(bpm,dur):
    return Track(str(bpm),str(bpm),bpm=bpm,duration=dur)

def _plan(out,entry,overlap):
    return TransitionPlan(out,entry,out,out+overlap,overlap,'pro_eq_swap')

def test_timeline_rejects_stretched_beyond_source():
    with pytest.raises(ValueError):
        _calculate_timeline_entries([_track(140,180),_track(138,100)],0,[_plan(80,40,60)])

def test_timeline_retains_valid_stretched_source():
    entries,total=_calculate_timeline_entries([_track(138,180),_track(140,99.5)],0,[_plan(80,40,60)])
    assert total==pytest.approx(80+60+(99.5-40-60*138/140))

def test_timeline_rejects_three_deck_overlap():
    with pytest.raises(ValueError):
        _calculate_timeline_entries([_track(140,180),_track(140,160),_track(140,160)],0,[_plan(80,40,54),_plan(60,40,20)])

def test_actual_blend_windows_cover_tail_and_distinguish_uncertain(monkeypatch):
    from hpg_core.transition_renderer import measure_blend_harmony
    keys=iter([('8A',.9),('8A',.9),('8A',.9),('2A',.9),('8A',.2),('2A',.9)])
    def measured(*args):
        key, confidence = next(keys)
        return dict(key=key, confidence=confidence, signal_status='harmonic_measured' if confidence >= .8 else 'tonality_unconfirmed')
    monkeypatch.setattr('hpg_core.transition_renderer._measure_local_key',measured)
    sr=1000; frames=23500
    audio=np.ones((frames,2),dtype=np.float32)
    result=measure_blend_harmony(audio,audio,sr,120,frames)
    assert [r['status'] for r in result]==['measured_compatible','conflict','unconfirmed']
    assert result[0]['start_s']==0 and result[-1]['end_s']==23.5
    assert all(a['end_s']==b['start_s'] for a,b in zip(result,result[1:]))


@pytest.mark.parametrize('delta_ms', [1.5, 2.0, -2.0, 5.859])
def test_nominal_marker_and_actual_kick_dsp(delta_ms):
    from hpg_core.transition_renderer import _synchronize_and_verify_kicks
    from hpg_core.downbeat import _beat_phase_from_fold
    sr=8000; bpm=120.; lead=2*sr
    def pulses(offset, seconds):
        mono=np.zeros(int(sr*seconds),dtype=np.float32)
        t=np.arange(round(.07*sr))/sr
        p=(.45*np.sin(2*np.pi*50*t)*np.exp(-t/.022)).astype(np.float32)
        for x in np.arange(.05+offset,seconds,.5):
            start=round(x*sr)
            if start>=0 and start+len(p)<=len(mono): mono[start:start+len(p)]+=p
        return np.repeat(mono[:,None],2,axis=1)
    a=pulses(0,12); b=pulses(delta_ms/1000,14)
    pa,_=_beat_phase_from_fold(a[:,0],sr,.5); pb,_=_beat_phase_from_fold(b[:,0],sr,.5)
    b[lead,1]+=.65
    trimmed=_align_beat_phase(a,b,bpm,sr,pa,pb,lead,True,preserve_cue=True)
    corrected=_synchronize_and_verify_kicks(a[:8*sr],trimmed,sr,bpm,8*sr,
        reference_phases=(pa,pb-lead/sr),preserve_cue=True)
    assert np.argmax(corrected[:,1])==0
    assert np.array_equal(corrected,trimmed)
