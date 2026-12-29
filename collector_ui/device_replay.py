"""Bounded read-only replay of grip JSONL and raw hand/finger Parquet values."""
from array import array
from bisect import bisect_right
import csv
from dataclasses import dataclass,field
import json
import math
from pathlib import Path
import statistics


@dataclass(frozen=True)
class DeviceSource:
    path: Path
    name: str
    kind: str
    owner: str
    side: str = ''
    frames: int = 0
    capture: dict | None = field(default=None,compare=False,repr=False)


def _json(path):
    try:return json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError):return {}


def _load_baseline(folder,kind):
    if kind not in ('glove','fingertip'):
        return None
    expected=256 if kind=='glove' else 160
    data=_json(folder/'adc_baseline.json')
    if data.get('available') is not True:
        return None
    values=data.get('baseline')
    if (isinstance(values,list) and kind=='glove' and len(values)==16
            and all(isinstance(row,list) and len(row)==16 for row in values)):
        values=[item for row in values for item in row]
    if not isinstance(values,list) or len(values)!=expected:
        return None
    try:
        parsed=[float(v) for v in values]
    except (TypeError,ValueError):
        return None
    if not all(math.isfinite(v) for v in parsed):
        return None
    return parsed


def device_sources_in(directory,capture=None):
    root=Path(directory)
    if (root/'reference').is_dir():root=root/'reference'
    if capture is None:
        for meta in [root/'ego/yctc/meta.json',root/'gripper1/yctc/meta.json',*sorted(root.glob('*/meta.json'))]:
            capture=_json(meta).get('capture')
            if capture:break
    capture=capture or {}
    folders=capture.get('reference',{}).get('device_directories',{})
    internal_sources={device['name'] for device in capture.get('devices',[]) if 'umi_owner' in device}
    owners={folder:name for name,folder in folders.items() if name not in internal_sources}
    result=[]
    for path in sorted(root.glob('*/grip.jsonl')):
        owner=owners.get(path.parent.name,path.parent.name)
        result.append(DeviceSource(path,owner+'/state','gripper',owner,capture=capture))
    for path in sorted(root.glob('*/data.parquet')):
        metadata=_json(path.parent/'meta.json')
        kind=metadata.get('kind')
        if kind not in ('glove','fingertip'):
            if path.parent.name.startswith('hand_'):kind='glove'
            elif path.parent.name.startswith('finger_'):kind='fingertip'
            else:continue
        owner=owners.get(path.parent.name,path.parent.name)
        side=metadata.get('logical_side',metadata.get('side','left' if path.parent.name.endswith('_1') else 'right'))
        result.append(DeviceSource(path,owner+'/data',kind,owner,side,capture=capture))
    return result


class DeviceReader:
    def __init__(self,source,cancelled=lambda:False):
        self.source=source;self.handle=None;self.parquet=None
        self.baseline=_load_baseline(source.path.parent,source.kind)
        self.times=array('q');self.sync_times=array('q');self.offsets=array('q');self.group=None;self.table=None
        try:
            if source.kind=='gripper':
                self.handle=source.path.open('rb')
                while True:
                    if cancelled():raise InterruptedError('device replay indexing cancelled')
                    offset=self.handle.tell();line=self.handle.readline()
                    if not line:break
                    if not line.strip():continue
                    row=json.loads(line)
                    self.offsets.append(offset)
                    stamp=row.get('host_monotonic_ns')
                    self.times.append(stamp if isinstance(stamp,int) else -1)
                    synced=row.get('window_time_ns')
                    if not isinstance(synced,int):
                        synced=row.get('sync_ns')
                    self.sync_times.append(synced if isinstance(synced,int) else -1)
                self.frames=len(self.offsets)
            else:
                import pyarrow.parquet as pq
                self.parquet=pq.ParquetFile(source.path)
                self.frames=self.parquet.metadata.num_rows
                self.starts=[];count=0
                for index in range(self.parquet.num_row_groups):
                    self.starts.append(count);count+=self.parquet.metadata.row_group(index).num_rows
                names=self.parquet.schema_arrow.names
                if source.kind=='fingertip':
                    wanted=['frame_index','device_timestamp_us','pressure_raw','pressure_valid','quat','imu_valid']
                else:
                    side=source.side
                    wanted=['frame_index',f'observation.tactile.{side}_glove_raw',
                            f'observation.imu.{side}.raw_physical_quaternion',
                            f'observation.imu.{side}.raw_valid_mask',f'observation.imu.{side}.device_timestamp_us']
                self.columns=[column for column in wanted if column in names]
                self._host_times(cancelled)
        except BaseException:
            self.close()
            raise
        intervals=[b-a for a,b in zip(self.times,self.times[1:]) if a>=0 and b>a]
        self.fps=1e9/statistics.median(intervals) if intervals else (60 if source.kind!='gripper' else 30)

    def _host_times(self,cancelled):
        # host_time.csv contains a historical *added* compatibility correction.
        # Undo that per-row correction first, then the replay calibration is
        # applied exactly once by software_frames. Never alter the source CSV.
        capture=self.source.capture or {}
        wall=capture.get('started_wall_ns');mono=capture.get('started_monotonic_ns')
        host_path=self.source.path.parent/'host_time.csv'
        if wall is None or mono is None or not host_path.is_file():return
        session=_json(self.source.path.parent/'session.json')
        history=session.get('time_corrections',[])
        if self.source.kind=='glove' and not history:return
        history=sorted(history,key=lambda row:row['first_row'])
        cursor=0;correction=0.0
        with host_path.open(newline='') as handle:
            for row in csv.DictReader(handle):
                if cancelled():raise InterruptedError('device replay indexing cancelled')
                index=int(row['frame_index'])
                while cursor<len(history) and history[cursor]['first_row']<=index:
                    correction=history[cursor]['milliseconds'];cursor+=1
                while len(self.times)<index:self.times.append(-1)
                if index>=self.frames:break
                self.times.append(int(row['host_us'])*1000-round(correction*1e6)-wall+mono)

    def at(self,index):
        if not 0<=index<self.frames:raise IndexError(index)
        if self.source.kind=='gripper':
            self.handle.seek(self.offsets[index]);row=json.loads(self.handle.readline())
            fields=row.get('controller_fields',{})
            return {'kind':'gripper','percent':row.get('percent',fields.get('PCT')),
                    'raw_state':fields.get('ST'),'controller_fields':fields,
                    'gripped_valid':row.get('gripped_valid') is True,
                    'status':f'保存行 {index+1}'}
        group=bisect_right(self.starts,index)-1
        if self.group!=group:
            self.table=self.parquet.read_row_group(group,columns=self.columns)
            self.group=group  # Exactly one Arrow row group is cached.
        row=self.table.slice(index-self.starts[group],1).to_pylist()[0]
        if self.source.kind=='fingertip':
            return {'kind':'fingertip','side':self.source.side,
                    'pressure':row.get('pressure_raw') if row.get('pressure_valid') else None,
                    'pressure_valid':row.get('pressure_valid'),'quaternion':row.get('quat'),
                    'imu_valid':[row.get('imu_valid',False)],'device_timestamp':row.get('device_timestamp_us')}
        side=self.source.side
        return {'kind':'glove','side':side,'pressure':row.get(f'observation.tactile.{side}_glove_raw'),
                'quaternion':row.get(f'observation.imu.{side}.raw_physical_quaternion'),
                'quaternion_order':'XYZW',
                'imu_valid':row.get(f'observation.imu.{side}.raw_valid_mask',[]),
                'device_timestamp':row.get(f'observation.imu.{side}.device_timestamp_us')}

    def close(self):
        if self.handle:self.handle.close()
        if self.parquet:self.parquet.close()


def fingertip_hardware_frames(source,reader,cancelled=lambda:False):
    """Map hardware trigger ID P -> fingertip data.parquet row via recording_window or FSIN sync pulses."""
    if source.kind!='fingertip' or reader.parquet is None:
        return None,''
    meta=_json(source.path.parent/'meta.json')
    window=meta.get('recording_window')
    if (isinstance(window,dict) and window.get('enabled')
            and window.get('alignment')=='hardware_trigger'
            and isinstance(window.get('start_trigger'),int)
            and isinstance(window.get('end_trigger'),int)):
        start_p,end_p=window['start_trigger'],window['end_trigger']
        step=max(1,int(window.get('samples_per_trigger',1)))
        mapping={}
        for offset,p in enumerate(range(start_p,end_p+1)):
            row_idx=offset*step
            if row_idx<reader.frames:
                mapping[p]=row_idx
        if mapping:
            return mapping,f'共同窗口硬件触发号对齐（每触发 {step} 次采样）'
    raw_path=source.path.parent/'raw_stream.bin'
    if not raw_path.is_file():
        return None,'缺少指套原始脉冲流 raw_stream.bin'
    from collector.devices.fingertip import protocol as F
    parser=F.FrameParser()
    burst=None;last_count=None
    pulse_edges={};ambiguous_pulses=set()
    with raw_path.open('rb') as handle:
        while True:
            if cancelled():return None,'已取消'
            chunk=handle.read(65536)
            if not chunk:break
            for frame in parser.feed(chunk):
                if frame.kind!=F.TYPE_SYNC_PULSE:continue
                pulse=F.parse_pulse(frame.payload)
                if pulse is None:continue
                if last_count is None:
                    if pulse.period_us!=0:
                        return None,f'指套首个同步脉冲周期非 0（{pulse.period_us} µs），无法确认起始触发号 P1'
                    burst=1
                else:
                    burst+=(pulse.count-last_count)&0xffffffff
                last_count=pulse.count
                if burst in pulse_edges or burst in ambiguous_pulses:
                    pulse_edges.pop(burst,None);ambiguous_pulses.add(burst)
                else:
                    pulse_edges[burst]=pulse.edge_us
    if not pulse_edges:
        return None,'raw_stream.bin 中无指套硬件同步脉冲报告'
    if 'device_timestamp_us' not in reader.parquet.schema_arrow.names:
        return None,'data.parquet 缺少 device_timestamp_us 字段'
    by_ts={};row_index=0
    for group in range(reader.parquet.num_row_groups):
        if cancelled():return None,'已取消'
        col=reader.parquet.read_row_group(group,columns=['device_timestamp_us']).column(0).to_pylist()
        for ts in col:
            if ts is not None:by_ts.setdefault(ts,[]).append(row_index)
            row_index+=1
    mapping={};ambiguous_edges=0
    for trigger,edge in pulse_edges.items():
        matches=by_ts.get(edge,[])
        if len(matches)==1:mapping[trigger]=matches[0]
        elif len(matches)>1:ambiguous_edges+=1
    note='指套硬件 FSIN 脉冲沿精确对齐'
    if ambiguous_pulses or ambiguous_edges:
        note+=f'（{len(ambiguous_pulses)+ambiguous_edges} 个重复项已留空）'
    return (mapping or None),note


def _is_hardware_synced(source):
    if source.kind!='fingertip':
        return False
    capture=source.capture or {}
    for device in capture.get('devices',[]):
        if isinstance(device,dict) and device.get('name')==source.owner:
            return device.get('sync')=='hw'
    return False


def make_worker_class(base):
    # Reuse the same bounded mailbox/lifetime contract as video playback,
    # without a circular import between the two GUI modules.
    class DeviceWorker(base):
        def run(self):
            from .device_preview import render_values
            from .playback_alignment import software_frames
            reader=None
            try:
                reader=DeviceReader(self.clip,lambda:self._closed)
                if self.clip.kind=='fingertip':
                    try:
                        self.trigger_map,self.alignment_note=fingertip_hardware_frames(
                            self.clip,reader,lambda:self._closed)
                    except (OSError,ValueError,TypeError,KeyError) as exc:
                        self.alignment_note=f'指套硬同步脉冲不可用：{exc}'
                if not self.trigger_map and not _is_hardware_synced(self.clip):
                    self.software_map,self.software_deltas,self.software_note=software_frames(
                        self.clip,self.source,reader.frames,self.calibration_ms,reader.fps,
                        lambda:self._closed,sample_times=reader.times,
                        sync_times=reader.sync_times if reader.sync_times else None)
                self.opened.emit(str(self.clip.path),{'frames':reader.frames,'fps':reader.fps,
                                                       'duration':reader.frames/max(1,reader.fps),'epoch':self.epoch,
                                                       'baseline':reader.baseline})
                while True:
                    with self._condition:
                        self._condition.wait_for(lambda:self._closed or self._request is not None)
                        if self._closed:break
                        index,epoch,position=self._request;self._request=None
                    data=reader.at(index);image=render_values(data)
                    info={'epoch':epoch,'index':index,'position':position,'device_data':data}
                    with self._condition:
                        if self._closed or epoch!=self._requested_epoch:continue
                        notify=self._pending is None;self._pending=(image,info)
                    if notify:self._available.emit()
            except Exception as exc:
                if not self._closed:self.failed.emit(str(self.clip.path),f'{type(exc).__name__}: {exc}',self.epoch)
            finally:
                if reader:reader.close()
    return DeviceWorker
