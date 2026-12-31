from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules,copy_metadata
root=Path(SPECPATH).parent
a=Analysis([str(root/'main.py')],pathex=[str(root)],datas=copy_metadata('huggingface_hub')+[(str(root/'config'),'config'),(str(root/'assets/brain-vault.ico'),'assets'),(str(root/'assets/electron.wav'),'assets'),(str(root/'tools/llama'),'tools/llama')],
    hiddenimports=['keyring.backends.Windows','huggingface_hub.hf_api','huggingface_hub.file_download'],
    excludes=['PySide6.QtWebEngineCore','PySide6.QtWebEngineWidgets','torch','tensorflow','numpy','IPython','tkinter'])
pyz=PYZ(a.pure)
exe=EXE(pyz,a.scripts,a.binaries,a.datas,[],name='MODEL VAULT',icon=str(root/'assets/brain-vault.ico'),console=False,upx=False)

