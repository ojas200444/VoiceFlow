import os, subprocess, sys, time
from pathlib import Path
R=Path.cwd(); sys.path[:0]=[str(R/"desktop_app"),str(R/"desktop_app/windows"),str(R/"desktop_daemon"),str(R/"backend")]
sys.argv=["x","y"]
import check_windows as C
from calls import WindowsMicApps
import winreg
KEY=WindowsMicApps.KEY
def dump(root):
    out={}
    for path in (KEY,KEY+"\\NonPackaged"):
        try: k=winreg.OpenKey(root,path)
        except OSError as e: out[path[-12:]]=str(e); continue
        i=0
        while True:
            try: n=winreg.EnumKey(k,i)
            except OSError: break
            i+=1
            try:
                with winreg.OpenKey(k,n) as s: out[n[-30:]]=(winreg.QueryValueEx(s,"LastUsedTimeStart")[0],winreg.QueryValueEx(s,"LastUsedTimeStop")[0])
            except OSError: out[n[-30:]]=None
    return out
sp=C.speech_file(); t0=time.monotonic(); p=C.pretend_zoom(14,sp)
for i in range(18):
    print(round(time.monotonic()-t0,1),"HKCU",dump(winreg.HKEY_CURRENT_USER)); time.sleep(1)
print("HKLM",dump(winreg.HKEY_LOCAL_MACHINE)); print("zoom:",p.communicate()[0])
print(subprocess.run(["reg","query","HKU"],capture_output=True,text=True).stdout)
# the other way: Windows' own list of recording sessions
try:
    from pycaw.pycaw import AudioUtilities, IAudioSessionManager2, IAudioSessionControl2
    import comtypes
    p=C.pretend_zoom(6,sp); time.sleep(3)
    enum=AudioUtilities.GetDeviceEnumerator()
    for flow,name in ((1,"capture"),(0,"render")):
        col=enum.EnumAudioEndpoints(flow,1)
        for i in range(col.GetCount()):
            d=col.Item(i); m=d.Activate(IAudioSessionManager2._iid_,comtypes.CLSCTX_ALL,None).QueryInterface(IAudioSessionManager2)
            se=m.GetSessionEnumerator()
            for j in range(se.GetCount()):
                c=se.GetSession(j).QueryInterface(IAudioSessionControl2); print(name,i,"pid",c.GetProcessId(),"state",c.GetState(),"zoom pid",p.pid)
    p.wait()
except Exception as e:
    import traceback; traceback.print_exc()
