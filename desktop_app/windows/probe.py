import os, subprocess, sys, time
from pathlib import Path
R=Path.cwd(); sys.path[:0]=[str(R/"desktop_app"),str(R/"desktop_app/windows"),str(R/"desktop_daemon"),str(R/"backend")]
T=Path(os.environ["TEMP"])/"probe dir é"; T.mkdir(exist_ok=True)
src=T/"d.cs"; src.write_text('using System;using System.IO;class D{static void Main(string[] a){File.AppendAllText(Environment.GetCommandLineArgs()[0]+".txt",string.Join("|",a)+"\\n");}}')
csc=r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
for n in ("setup","app"): subprocess.run([csc,"/nologo",f"/out:{T/(n+'.exe')}",str(src)],check=True)
victim=subprocess.Popen(["ping","-n","60","127.0.0.1"],stdout=subprocess.DEVNULL)
from updater import Updater
u=Updater("0","",T,None); (u.folder/"pending.json").write_text("{}")
e,g=sys.executable,os.getpid; sys.executable,os.getpid=str(T/"app.exe"),lambda:victim.pid
u._install_windows(T/"setup.exe",quietly=True); sys.executable,os.getpid=e,g
time.sleep(4); print("before:",[f.name for f in T.glob("*.txt")]); victim.kill(); time.sleep(8)
print("after:",{f.name:f.read_text() for f in T.glob("*.txt")},"pending:",(u.folder/"pending.json").exists())
print("apply.log:",(u.folder/"apply.log").read_text(errors="replace"))
sys.argv=["x","y"]
import check_windows as C
sp=C.speech_file(); p=C.pretend_zoom(9,sp); time.sleep(5)
from calls import WindowsMicApps
print("mic apps:",WindowsMicApps()._in_use(),[a for a in WindowsMicApps()()]); print("zoom:",p.communicate()[0]); print("later:",WindowsMicApps()._in_use())
