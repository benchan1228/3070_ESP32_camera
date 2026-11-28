from pathlib import Path
import urllib.request,hashlib,json
root=Path('/root/autodl-tmp/dashboard/face-models');root.mkdir(exist_ok=True)
items=[('face_detection_yunet','face_detection_yunet_2023mar.onnx'),('face_recognition_sface','face_recognition_sface_2021dec.onnx')]
for folder,name in items:
 pointer=urllib.request.urlopen('https://raw.githubusercontent.com/opencv/opencv_zoo/main/models/'+folder+'/'+name,timeout=30).read().decode()
 expected=next(s.split('sha256:')[1] for s in pointer.splitlines() if s.startswith('oid '))
 path=root/name
 if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
  with urllib.request.urlopen('https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/'+folder+'/'+name,timeout=40) as r: data=r.read()
  assert hashlib.sha256(data).hexdigest()==expected
  path.write_bytes(data)
 print(name,path.stat().st_size,expected,flush=True)
 for license in ['LICENSE']:
  (root/(folder+'-LICENSE')).write_bytes(urllib.request.urlopen('https://raw.githubusercontent.com/opencv/opencv_zoo/main/models/'+folder+'/'+license,timeout=20).read())
