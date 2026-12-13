"""Small post-deployment CPU/GPU smoke test; no network or model downloads."""
import importlib, json, os
import torch
packages = ["numpy","pandas","scipy","matplotlib","statsmodels","sklearn","openpyxl","pyarrow","pyulog","cv2","transformers","accelerate","ultralytics","onnxruntime","mlflow"]
for package in packages:
    importlib.import_module(package)
devices = []
for i in range(torch.cuda.device_count()):
    with torch.cuda.device(i):
        a = torch.ones((64,64), device=f"cuda:{i}")
        result = (a @ a)[0,0].item()
        assert result == 64
        devices.append({"index":i,"name":torch.cuda.get_device_name(i),"result":result})
assert devices, "Run with at least one authorized GPU"
print(json.dumps({"torch":torch.__version__,"cuda":torch.version.cuda,"imports":packages,"devices":devices}))
