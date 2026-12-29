"""Raw device values in live and recorded preview; no fabricated force/grasp."""
import json
import os
import struct
import time

import pytest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
pytest.importorskip('PySide6')
from PySide6.QtWidgets import QApplication

from collector_ui.device_preview import packet_values,summary
from collector_ui.decoders import make_decoder
from collector_ui.device_replay import DeviceReader,device_sources_in
from collector_ui.playback import PlaybackDialog,recordings_in
from collector.core.packet import Packet
from collector.devices.glove import protocol as G
from collector.devices.fingertip import protocol as F


@pytest.fixture(scope='module')
def app():return QApplication.instance() or QApplication([])


def pump(app,predicate):
    end=time.monotonic()+5
    while time.monotonic()<end:
        app.processEvents()
        if predicate():return True
        time.sleep(.005)
    return False


def test_live_controller_has_opening_and_raw_state_not_no_preview(app):
    packet=Packet('umi1/state',3,100,b'STATE ST=1 PCT=63\r\n','esp32_state',meta={'PCT':63,'ST':1})
    data=packet_values([packet])
    assert data['percent']==63 and data['raw_state']==1 and not data['gripped_valid']
    assert '63' in summary(data) and '不作为已验证抓握' in summary(data)
    assert not make_decoder('esp32_state').feed([packet],False).isNull()
    tactile=packet_values([Packet('umi1/tactile_left',0,100,b'JPEG','mjpeg')])
    assert '未解算' in summary(tactile) and 'force' not in tactile


def test_fingertip_imu_is_visible_even_before_any_pressure_frame(app):
    raw=F.make_frame(F.TYPE_IMU,1,100,struct.pack('<Hhhhh',1,16384,0,0,0),version=(0,0,151))
    packet=Packet('finger/frames',0,100,raw,'stouch_c_frame',meta={'kind':'imu'})
    values=packet_values([packet])
    assert values['quaternion']==[1.,0.,0.,0.] and values['imu_valid']==[True]
    assert not make_decoder('stouch_c_frame').feed([packet],False).isNull()


def hand_recording(root,kind):
    from collector.storage.hands import HandWriter
    from collector.storage.config import ReferenceConfig,TimeCompensation
    capture={'devices':[{'name':'left','type':kind,'streams':['left/data']}],
             'reference':{'device_directories':{'left':'hand_1' if kind=='glove' else 'finger_1'}},
             'started_wall_ns':10**18,'started_monotonic_ns':10**9}
    folder=root/('hand_1' if kind=='glove' else 'finger_1')
    compensation=TimeCompensation()
    writer=HandWriter(folder,kind,'left',{},ReferenceConfig(video=False,row_group_rows=2),compensation,
                      lambda p:p.meta['host_wall_ns'])
    for i in range(4):
        if i==2:compensation.set_ms(25)
        pressure=G.pack_pressure(list(range(256))) if kind=='glove' else F.pack_12bit(list(range(160)))
        imu=b'\xff\xff'+struct.pack('<64h',*([16384,0,0,0]*16)) if kind=='glove' else struct.pack('<Hhhhh',1,16384,0,0,0)
        version=(2,0,6) if kind=='glove' else (0,0,151)
        for j,(k,payload) in enumerate([(F.TYPE_PRESSURE,pressure),(F.TYPE_IMU,imu)]):
            raw=F.make_frame(k,2*i+j,1000000+i*40000,payload,version=version)
            writer.packet(Packet('left/data',2*i+j,10**9+i*40000000,raw,'stouch_g_frame' if kind=='glove' else 'stouch_c_frame',
                                 meta={'host_wall_ns':10**18+i*40000000}))
    writer.close()
    metadata=json.loads((folder/'meta.json').read_text());metadata['capture']=capture
    (folder/'meta.json').write_text(json.dumps(metadata))
    return folder


@pytest.mark.parametrize('kind',['glove','fingertip'])
def test_hand_reader_reconstructs_raw_receipts_and_caches_one_group(tmp_path,kind):
    hand_recording(tmp_path,kind)
    sources=device_sources_in(tmp_path)
    assert len(sources)==1
    reader=DeviceReader(sources[0])
    try:
        assert list(reader.times)==[10**9+i*40000000 for i in range(4)]
        assert len(reader.at(0)['pressure'])==(256 if kind=='glove' else 160)
        assert reader.at(0)['quaternion'][:4]==([0,0,0,1] if kind=='glove' else [1,0,0,0])
        reader.at(3);assert reader.group==1 and reader.table.num_rows==2
        reader.at(0);assert reader.group==0
    finally:reader.close()


@pytest.mark.parametrize('kind',['glove','fingertip'])
def test_hand_only_recording_has_device_replay_and_frame_step(app,tmp_path,kind):
    hand_recording(tmp_path,kind)
    assert recordings_in(tmp_path)==[tmp_path]
    dialog=PlaybackDialog(tmp_path)
    dialog.show()
    try:
        assert pump(app,lambda:not dialog._opening and dialog._inflight is None and dialog.frame_count==4)
        assert not dialog.scroll.isVisible() and dialog.data_scroll.isVisible()
        card=dialog.device_panel.cards['left']
        assert len(card.values['left/data']['pressure']) in (160,256)
        dialog.next_button.click()
        assert pump(app,lambda:dialog.position==1 and dialog._inflight is None)
        assert card.values['left/data']['imu_valid']
    finally:dialog.close()


@pytest.mark.parametrize('kind',['glove','fingertip'])
def test_video_and_hand_show_together_in_one_view(app,tmp_path,kind):
    from test_gui_playback import take,timed_source
    take(tmp_path)
    timed_source(tmp_path/'ego/yctc/frames.csv',count=10,period_ns=40000000)
    hand_recording(tmp_path,kind)
    dialog=PlaybackDialog(tmp_path)
    dialog.show()
    try:
        assert pump(app,lambda:not dialog._opening and dialog._inflight is None)
        assert dialog.scroll.isVisible() and dialog.data_scroll.isVisible()
        assert 'left' in dialog.device_panel.cards and 'ego' not in dialog.device_panel.cards
        assert all(tile.pixmap is not None for tile in dialog.tiles.values())
    finally:dialog.close()


def test_fingertip_hardware_playback_aligns_by_fsin_pulse_not_software_time(app,tmp_path):
    from collector.storage.hands import HandWriter
    from collector.storage.config import ReferenceConfig,TimeCompensation
    from test_gui_playback import take,trigger_csv
    take(tmp_path)
    trigger_csv(tmp_path/'ego/yctc/frames.csv',range(2,12))
    capture={'devices':[{'name':'ego','type':'ego_yctc','sync':'source','streams':['ego/stereo']},
                        {'name':'left','type':'fingertip','sync':'hw','streams':['left/frames','left/pulses']}],
             'reference':{'device_directories':{'left':'finger_1'}},
             'started_wall_ns':10**18,'started_monotonic_ns':10**9}
    folder=tmp_path/'finger_1'
    writer=HandWriter(folder,'fingertip','left',{},ReferenceConfig(video=False,row_group_rows=4),
                      TimeCompensation(),lambda p:p.meta['host_wall_ns'])
    for row in range(12):
        ts=1000000+row*16667
        if row%2==0:
            pulse_idx=row//2+1
            pulse_payload=struct.pack('<III',10+pulse_idx,ts,0 if pulse_idx==1 else 33334)
            pulse_raw=F.make_frame(F.TYPE_SYNC_PULSE,row*3,ts,pulse_payload,version=(0,0,151))
            writer.wire(pulse_raw,10**18+row*16667000,10**9+row*16667000)
        pressure=F.pack_12bit([600+row*10]*160)
        imu=struct.pack('<Hhhhh',1,16384,0,0,0)
        for j,(k,payload) in enumerate([(F.TYPE_PRESSURE,pressure),(F.TYPE_IMU,imu)]):
            raw=F.make_frame(k,row*3+j+1,ts,payload,version=(0,0,151))
            writer.wire(raw,10**18+row*16667000,10**9+row*16667000)
            writer.packet(Packet('left/frames',row*3+j+1,10**9+row*16667000,raw,'stouch_c_frame',
                                 meta={'host_wall_ns':10**18+row*16667000}))
    writer.close()
    for meta_path in (folder/'meta.json',tmp_path/'ego/yctc/meta.json'):
        meta=json.loads(meta_path.read_text());meta['capture']=capture
        meta_path.write_text(json.dumps(meta))
    dialog=PlaybackDialog(tmp_path)
    dialog.show()
    try:
        assert pump(app,lambda:not dialog._opening and dialog._inflight is None)
        assert dialog.alignment.currentData()=='trigger'
        assert dialog.trigger_start==2 and dialog.frame_count==5  # P2..P6
        assert '软件设备' not in dialog.note.text()
        card=dialog.device_panel.cards['left']
        # P2 is pulse #2 -> row 2 (ts = 1000000 + 2*16667 = 1033334)
        assert card.values['left/data']['device_timestamp']==1033334
        assert '硬件同步 P2' in card.labels['left/data'].text()
        dialog.next_button.click()
        assert pump(app,lambda:dialog.position==1 and dialog._inflight is None)
        # P3 is pulse #3 -> row 4 (ts = 1000000 + 4*16667 = 1066668)
        assert card.values['left/data']['device_timestamp']==1066668
    finally:dialog.close()


def test_grip_replay_and_time_matching_follow_the_hardware_axis(app,tmp_path):
    from test_gui_playback import take,timed_source
    take(tmp_path)
    timed_source(tmp_path/'ego/yctc/frames.csv',count=24,period_ns=40000000)
    folder=tmp_path/'gripper1';folder.mkdir()
    path=folder/'grip.jsonl'
    path.write_text(''.join(json.dumps({'host_monotonic_ns':10**9+i*40000000,
        'percent':i*5,'controller_fields':{'ST':1,'PCT':i*5},'gripped':0,'gripped_valid':False})+'\n' for i in range(24)))
    before=path.read_bytes()
    dialog=PlaybackDialog(tmp_path)
    try:
        assert pump(app,lambda:not dialog._opening and dialog._inflight is None)
        card=dialog.device_panel.cards['gripper1']
        assert card.values['gripper1/state']['percent']==0
        dialog.slider.setValue(5)
        assert pump(app,lambda:dialog.position==5 and dialog._inflight is None)
        assert card.values['gripper1/state']['percent']==25
        assert not card.values['gripper1/state']['gripped_valid']
        assert path.read_bytes()==before
    finally:dialog.close()


def test_raw_h264_checkbox_defaults_off_and_updates_saved_profile(app,tmp_path):
    from collector_ui.main_window import MainWindow
    from collector.core.profile import Profile
    window=MainWindow(profiles_dir=tmp_path,root=tmp_path)
    try:
        selected=Profile.from_dict({'devices':[{'name':'ego','type':'sim_source'}],
                                    'storage':{'format':'raw'}})
        window.profile_box.addItem('sim',selected)
        assert not window.retain_h264.isChecked()
        window.retain_h264.setChecked(True)
        assert window.profile.storage['retain_h264'] is True
    finally:window.close()
