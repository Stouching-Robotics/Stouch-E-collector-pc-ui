"""Visible millisecond clock and a dynamic ArUco display-state identifier."""
import argparse,json,time
from pathlib import Path
import cv2
from PySide6.QtCore import Qt,QTimer,QRectF
from PySide6.QtGui import QPainter,QFont,QImage
from PySide6.QtWidgets import QApplication,QWidget

p=argparse.ArgumentParser();p.add_argument('--log',required=True);p.add_argument('--state-period-ms',type=int,default=137);args=p.parse_args()
app=QApplication([])
class Clock(QWidget):
    def __init__(self):
        super().__init__();self.setWindowTitle('UMI synchronization clock');self.seq=0;self.epoch=time.monotonic_ns()
        self.log=Path(args.log).open('w');self.logged=-1
        self.dictionary=cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_6X6_1000)
        self.timer=QTimer(self);self.timer.timeout.connect(self.tick);self.timer.start(16);self.tick()
    def tick(self):
        self.mono=time.monotonic_ns();self.seq=(self.mono-self.epoch)//(args.state_period_ms*1000000);self.wall=time.time_ns()//1000000
        a=cv2.aruco.generateImageMarker(self.dictionary,self.seq%1000,400)
        self.marker=QImage(a.data,400,400,400,QImage.Format_Grayscale8).copy();self.update()
    def paintEvent(self,event):
        p=QPainter(self);p.fillRect(self.rect(),Qt.white);p.scale(self.width()/1920,self.height()/1080)
        p.setPen(Qt.black);p.setFont(QFont('DejaVu Sans Mono',36))
        p.drawText(QRectF(260,60,1400,90),Qt.AlignCenter,'UMI  STEREO / DECXIN  SYNC')
        stamp=time.strftime('%H:%M:%S',time.localtime(self.wall/1000))+f'.{self.wall%1000:03d}'
        p.setFont(QFont('DejaVu Sans Mono',135,QFont.Bold));p.drawText(QRectF(80,180,1760,230),Qt.AlignCenter,stamp)
        p.setFont(QFont('DejaVu Sans Mono',30));p.drawText(QRectF(260,430,1400,70),Qt.AlignCenter,f'DISPLAY FRAME {self.seq:08d}')
        p.drawImage(QRectF(760,560,400,400),self.marker)
        p.setFont(QFont('DejaVu Sans Mono',22));p.drawText(QRectF(260,1010,1400,60),Qt.AlignCenter,f'Optical state holds {args.state_period_ms} ms; labels are not presentation timestamps');p.end()
        if self.seq!=self.logged:
            self.log.write(json.dumps({'seq':self.seq,'marker_id':self.seq%1000,'monotonic_ns':self.mono,'wall_ms':self.wall})+'\n');self.log.flush();self.logged=self.seq
    def keyPressEvent(self,event):
        if event.key()==Qt.Key_Escape:self.close()
clock=Clock();clock.showFullScreen();app.exec()
