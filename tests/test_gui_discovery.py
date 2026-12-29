"""Device discovery stays responsive and builds profiles from real scan results."""
import json
import os
import threading
import time

import pytest

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
pytest.importorskip('PySide6')
from PySide6.QtCore import Qt,QTimer
from PySide6.QtWidgets import QApplication

from collector_ui.discovery import DeviceDiscoveryDialog, DiscoveryWorker
from collector_ui.main_window import MainWindow
from collector.core.profile import Profile


@pytest.fixture(scope='module')
def app():return QApplication.instance() or QApplication([])


def pump(app,predicate,timeout=3):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        app.processEvents()
        if predicate():return True
        time.sleep(.005)
    return False


def scan():
    return {'devices':[
        {'id':'yctc:CAM','type':'ego_yctc','identity':{'serial':'CAM'},'usb_path':'1-1',
         'options':{'device':'/dev/fake_source'}},
        {'id':'glove:L','type':'glove','identity':{'side':'left'},'usb_path':'1-2',
         'options':{'port':'/dev/fake_left','side':'left'}},
        {'id':'decxin-port:1-3','type':'decxin','identity_scope':'current_usb_attachment',
         'usb_path':'1-3','options':{'device':'/dev/fake_wrist'}}], 'issues':[],'endpoints':[]}


def test_discovery_runs_in_background_and_selected_devices_make_a_recordable_profile(app):
    threads=[];release=threading.Event()
    def slow_scan():
        threads.append(threading.get_ident());release.wait(2);return scan()
    dialog=DeviceDiscoveryDialog(scan_function=slow_scan)
    dialog.start_scan();assert dialog.scanning and not dialog.use_button.isEnabled()
    app.processEvents()
    assert threads and threads[0]!=threading.get_ident()
    release.set()
    assert pump(app,lambda:dialog.table.rowCount()==3)
    assert dialog.use_button.isEnabled()
    profile=dialog.selected_profile
    assert [(device.type,device.name) for device in profile.devices]==[
        ('ego_yctc','ego'),('glove','glove_left'),('decxin','wrist1')]
    assert profile.devices[0].options['expected_serial']=='CAM'
    assert profile.devices[-1].options['associate_triggers'] is True
    assert profile.storage['format']=='reference'
    dialog.close()


def test_scan_issue_and_unsupported_platform_do_not_enable_recording(app):
    report=scan();report['issues']=[{'error':'identity mismatch'}]
    dialog=DeviceDiscoveryDialog(scan_function=lambda:report)
    dialog.start_scan();assert pump(app,lambda:dialog.table.rowCount()==3)
    assert not dialog.use_button.isEnabled() and 'identity mismatch' in dialog.problem.text()
    def failure():raise NotImplementedError('unsupported platform')
    dialog.scan_function=failure;dialog.start_scan()
    assert pump(app,lambda:'unsupported platform' in dialog.problem.text())
    assert dialog.table.rowCount()==0 and not dialog.use_button.isEnabled()
    dialog.close()


def test_multiple_sources_need_an_explicit_selection_and_sync_reuse_is_explicit(app):
    report=scan();report['devices'].append({**report['devices'][0],'id':'yctc:OTHER',
        'identity':{'serial':'OTHER'},'options':{'device':'/dev/other'}})
    previous=Profile.from_dict({'devices':[],'software_sync':{'calibration':{'example':1}}})
    dialog=DeviceDiscoveryDialog(current_profile=previous,scan_function=lambda:report)
    dialog.start_scan();assert pump(app,lambda:dialog.table.rowCount()==4)
    assert dialog.source_box.currentData() is None and not dialog.use_button.isEnabled()
    dialog.source_box.setCurrentIndex(1)
    assert dialog.use_button.isEnabled() and dialog.selected_profile.software_sync is None
    dialog.reuse_sync.setChecked(True)
    assert dialog.selected_profile.software_sync==previous.software_sync
    dialog.close()


def test_main_window_can_use_an_in_memory_discovered_profile(app,tmp_path):
    window=MainWindow(profiles_dir=tmp_path/'missing',root=tmp_path/'out')
    try:
        profile=Profile.from_dict({'devices':[{'type':'ego_yctc','name':'ego',
                                  'options':{'device':'/dev/fake_source'}}]})
        window.profile_box.addItem('查找设备：当前选择',profile)
        assert window.profile.devices[0].options['device']=='/dev/fake_source'
        assert window.find_button.isEnabled() and window.start_button.isEnabled()
        class BusyDialog:scanning=True
        window.discovery_dialog=BusyDialog()
        window.refresh()
        assert not window.find_button.isEnabled() and not window.start_button.isEnabled()
    finally:window.close()


def test_main_window_find_button_applies_the_modal_selection(app,tmp_path,monkeypatch):
    from collector_ui import main_window
    class Dialog(DeviceDiscoveryDialog):
        def __init__(self,*args,**kwargs):super().__init__(*args,scan_function=scan,**kwargs)
    monkeypatch.setattr(main_window,'DeviceDiscoveryDialog',Dialog)
    window=MainWindow(profiles_dir=tmp_path/'none',root=tmp_path/'out')
    timer=QTimer(interval=10)
    def choose():
        dialog=window.discovery_dialog
        if dialog and dialog.use_button.isEnabled():
            timer.stop();dialog.use_button.click()
    timer.timeout.connect(choose);timer.start()
    QTimer.singleShot(2000,lambda:window.discovery_dialog.reject() if window.discovery_dialog else None)
    try:
        window.find_button.click()
        assert window.profile is not None
        assert [device.name for device in window.profile.devices]==['ego','glove_left','wrist1']
        assert window.profile_box.currentText()=='查找设备：当前选择'
    finally:timer.stop();window.close()


def test_umi_discovery_defaults_to_software_sync_mode(app):
    report = {
        'devices': [{
            'id': 'umi:LEFT',
            'type': 'umi',
            'identity': {'bound_stereo_serial': 'S1'},
            'usb_path': '1-2',
            'options': {
                'rgb_device': '/dev/fake_rgb',
                'tactile_left': '/dev/fake_tl',
                'tactile_right': '/dev/fake_tr',
                'controller_port': '/dev/fake_ctrl',
            },
            'components': {'stereo': {'path': '/dev/fake_stereo', 'identity': {'serial': 'S1'}}},
        }],
        'issues': [],
        'endpoints': [],
    }
    dialog = DeviceDiscoveryDialog(scan_function=lambda: report)
    try:
        dialog.start_scan()
        assert pump(app, lambda: dialog.table.rowCount() == 1)
        assert dialog.mode_box.isEnabled()
        assert dialog.mode_box.currentData() == 'software'
        assert '软件同步' in dialog.mode_box.currentText()
        assert dialog.selected_profile is not None
        umi_entry = next(d for d in dialog.selected_profile.devices if d.type == 'umi')
        assert umi_entry.options['sync_mode'] == 'software'
        # User can still explicitly switch to hardware trigger mode.
        dialog.mode_box.setCurrentIndex(1)
        assert dialog.mode_box.currentData() == 'hardware'
        umi_hw = next(d for d in dialog.selected_profile.devices if d.type == 'umi')
        assert umi_hw.options['sync_mode'] == 'hardware'
    finally:
        dialog.close()



def _umi(serial, path):
    identity = {"bound_stereo_serial": serial, "controller_serial": f"CTRL-{serial}"}
    return {"id": f"umi:{serial}", "type": "umi", "identity": identity, "usb_path": path,
            "components": {"stereo": {"path": f"/fake/cam{serial}", "identity": {"serial": serial}}},
            "options": {"rgb_device": f"/fake/rgb{serial}", "controller_port": f"/fake/tty{serial}",
                        "tactile_left": f"/fake/left{serial}", "tactile_right": f"/fake/right{serial}",
                        "identity": identity}}


def test_dual_umi_no_ego_profile_bandwidth_warning_and_offset(app, tmp_path, monkeypatch):
    from collector.apps.controller import describe_profile
    from collector_ui import discovery
    from collector_ui.stage import display_devices_for_profile
    from collector_ui.sync_dialog import SoftwareSyncDialog

    monkeypatch.setattr(discovery, "USB_SYSFS", tmp_path)
    report = {"devices": [_umi("B", "1-3.1"), _umi("A", "1-3.2")], "issues": [], "endpoints": []}
    dialog = DeviceDiscoveryDialog(scan_function=lambda: report)
    dialog.show()
    try:
        dialog.start_scan()
        assert pump(app, lambda: dialog.table.rowCount() == 2 and not dialog.scanning)
        assert dialog.source_box.currentData() is None and dialog.mode_box.currentData() == "software"
        assert dialog.use_button.isEnabled() and dialog.save_button.isEnabled()
        assert "10 路" in dialog.details.text()
        if discovery.sys.platform.startswith("linux"):
            assert dialog.bandwidth_warning.isVisible()
            assert "带宽" in dialog.bandwidth_warning.text() and "usb1" in dialog.bandwidth_warning.text()
        config = dialog.selected_profile
        info = describe_profile(config)
        assert info["valid"] and config.software_sync is not None
        assert config.devices[0].options["device"] == "/fake/camA"
        cards = display_devices_for_profile(config, info["devices"])
        assert {card["name"]: len(card["streams"]) for card in cards} == {"umi1": 5, "umi2": 5}
        assert dialog.sync_config_button.isEnabled()
        settings = SoftwareSyncDialog(config)
        try:
            assert settings.enable_box.isChecked() and not settings.enable_box.isEnabled()
            assert settings.source_delay_spin.value() == 112
            assert "夹爪 1" in settings.table.item(0, 0).text()
            assert settings.table.item(1, 0).text().startswith("umi2/stereo")
            assert "gripper1/stereo" not in settings.offset_controls
            stereo = settings.offset_controls["umi2/stereo"]
            assert stereo.isEnabled() and stereo.value() == 0
            stereo.setValue(-3.5)
            offsets = settings.build_software_sync()["device_offsets_ms"]
            assert offsets["umi2/stereo"] == -3.5 and offsets["umi2/rgb"] == 0
        finally:
            settings.close()
        dialog.mode_box.setCurrentIndex(1)
        assert not dialog.use_button.isEnabled() and dialog.selected_profile is None
        dialog.mode_box.setCurrentIndex(0)
        dialog.table.item(0, 0).setCheckState(Qt.Unchecked)
        assert not dialog.bandwidth_warning.isVisible()
        assert dialog.use_button.isEnabled() and dialog.selected_profile.software_sync is None
    finally:
        dialog.close()


def test_sysfs_root_hubs_on_one_host_controller(tmp_path, monkeypatch):
    from collector_ui import discovery
    if not discovery.sys.platform.startswith("linux"):
        pytest.skip("Linux USB root topology")
    devices = tmp_path / "bus"
    devices.mkdir()
    monkeypatch.setattr(discovery, "USB_SYSFS", devices)
    for bus, controller in [(1, "0000:00:14.0"), (2, "0000:00:14.0"), (3, "0000:02:00.0")]:
        hub = tmp_path / controller / f"usb{bus}"
        hub.mkdir(parents=True)
        (devices / hub.name).symlink_to(hub)
    assert discovery.shared_usb_controller([_umi("A", "1-2.1"), _umi("B", "2-4")]) == "usb1 / usb2"
    assert discovery.shared_usb_controller([_umi("A", "1-2"), _umi("B", "3-7")]) is None
    assert discovery.shared_usb_controller([_umi("A", ""), _umi("B", "")]) is None


def test_discovery_waits_for_queued_gui_result_even_after_worker_returns(app, monkeypatch):
    finished = threading.Event()
    run = DiscoveryWorker._run

    def scan_and_notify(worker):
        run(worker)
        finished.set()

    monkeypatch.setattr(DiscoveryWorker, "_run", scan_and_notify)
    dialog = DeviceDiscoveryDialog(scan_function=scan)
    try:
        dialog.start_scan()
        first = dialog.worker
        # Block delivery on the GUI thread until the scan has already returned.
        assert finished.wait(2)
        assert dialog.scanning
        dialog.start_scan()
        assert dialog.worker is first
        assert pump(app, lambda: not dialog.scanning)
        assert dialog.table.rowCount() == 3
        assert dialog.use_button.isEnabled()
    finally:
        dialog.close()


def test_discovery_start_failure_allows_retry(app, monkeypatch):
    def cannot_start(worker):
        raise RuntimeError('cannot create thread')

    dialog = DeviceDiscoveryDialog(scan_function=scan)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(DiscoveryWorker, "start", cannot_start)
            dialog.start_scan()
        assert not dialog.scanning and dialog.scan_button.isEnabled()
        assert "cannot create thread" in dialog.problem.text()
        dialog.start_scan()
        assert pump(app, lambda: not dialog.scanning)
        assert dialog.use_button.isEnabled()
    finally:
        dialog.close()


def test_discovery_issues_are_shown_prominently_in_top_status_banner(app):
    report = {
        'devices': [],
        'issues': [{'type': 'umi', 'usb_path': '1-1.2.1', 'error': 'UMI requires two tactile cameras; found 1'}],
        'endpoints': [],
    }
    dialog = DeviceDiscoveryDialog(scan_function=lambda: report)
    try:
        dialog.start_scan()
        assert pump(app, lambda: not dialog.scanning)
        assert 'UMI requires two tactile cameras' in dialog.status.text()
        assert not dialog.use_button.isEnabled()
    finally:
        dialog.close()


def test_startup_with_profiles_dir_does_not_autoselect_example_profile(app, tmp_path):
    (tmp_path / 'ego.json').write_text(json.dumps({
        'devices': [{'type': 'sim_source', 'name': 'ego', 'options': {'hz': 30}}]
    }), encoding='utf-8')
    window = MainWindow(profiles_dir=tmp_path, root=tmp_path / 'out')
    try:
        assert window.profile is None
        assert len(window.tiles) == 0
        assert window.profile_box.count() == 2  # placeholder + ego.json
        assert window.profile_box.currentData() is None
    finally:
        window.close()


def test_independent_ego_plus_two_umis_software_sync_dialog_and_discovery(app):
    from collector_ui.sync_dialog import SoftwareSyncDialog

    def scan_triple():
        return {
            'devices': [
                {'id': 'ego_yctc:EGO0', 'type': 'ego_yctc', 'options': {'device': '/dev/ego0'},
                 'identity': {'serial': 'EGO0', 'firmware': 'V8'}},
                {'id': 'umi:A', 'type': 'umi', 'usb_path': '1-1',
                 'components': {'stereo': {'path': '/dev/stereoA', 'usb_path': '1-1.1', 'identity': {'serial': 'SA'}}},
                 'options': {'controller_port': '/dev/ttyA', 'rgb_device': '/dev/rgbA',
                             'tactile_left': '/dev/leftA', 'tactile_right': '/dev/rightA',
                             'identity': {'controller_serial': 'ESPA', 'bound_stereo_serial': 'SA'}}},
                {'id': 'umi:B', 'type': 'umi', 'usb_path': '2-1',
                 'components': {'stereo': {'path': '/dev/stereoB', 'usb_path': '2-1.1', 'identity': {'serial': 'SB'}}},
                 'options': {'controller_port': '/dev/ttyB', 'rgb_device': '/dev/rgbB',
                             'tactile_left': '/dev/leftB', 'tactile_right': '/dev/rightB',
                             'identity': {'controller_serial': 'ESPB', 'bound_stereo_serial': 'SB'}}},
            ],
            'issues': [],
            'endpoints': [],
        }

    dialog = DeviceDiscoveryDialog(scan_function=scan_triple)
    try:
        dialog.start_scan()
        assert pump(app, lambda: not dialog.scanning)
        # Select independent Ego as sync source and software sync mode
        ego_idx = next(i for i in range(dialog.source_box.count()) if dialog.source_box.itemData(i) is not None)
        sw_idx = next(i for i in range(dialog.mode_box.count()) if dialog.mode_box.itemData(i) == 'software')
        dialog.source_box.setCurrentIndex(ego_idx)
        dialog.mode_box.setCurrentIndex(sw_idx)
        dialog.validate_selection()
        prof = dialog.selected_profile
        assert prof is not None
        assert prof.software_sync is not None
        assert [e.options.get('stereo_device') for e in prof.devices[1:]] == ['/dev/stereoA', '/dev/stereoB']
        assert '11 路' in dialog.details.text()

        sync_dlg = SoftwareSyncDialog(prof)
        try:
            assert '3 台双目' in sync_dlg.enable_box.text()
            assert not sync_dlg.enable_box.isEnabled()
            assert sync_dlg.enable_box.isChecked()
            assert 'umi1/stereo' in sync_dlg.offset_controls
            assert 'umi2/stereo' in sync_dlg.offset_controls
        finally:
            sync_dlg.close()
    finally:
        dialog.close()
