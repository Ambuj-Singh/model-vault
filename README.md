<p align="center">
  <img src="assets/brain-vault.png" width="96" height="96" alt="MODEL VAULT circuit brain inside a vault">
</p>

# MODEL VAULT 1.1 Beta

**Find, download, verify and organize AI model files on Windows x64.** Keep a searchable library on an internal drive or external SSD, resume interrupted downloads and manage split GGUF models from one desktop app.

MODEL VAULT manages model files. Use a separate inference engine to run them. The standalone executable needs neither a Python installation nor a GPU.

[Quick start](#quick-start) · [Screenshots](#screenshots) · [Discovery](#find-a-model) · [Downloads](#manage-downloads) · [GGUF](#multipart-gguf) · [Library](#my-vault) · [Settings](#settings) · [Troubleshooting](#troubleshooting) · [Build](#build-and-verify)

## Quick start

1. **Install.** Download [MODEL-VAULT.exe](https://github.com/Ambuj-Singh/model-vault/releases/download/v1.1.0-beta.1/MODEL-VAULT.exe) from the [Windows x64 prerelease](https://github.com/Ambuj-Singh/model-vault/releases/tag/v1.1.0-beta.1) and run it. If you downloaded the source archive, follow [Build and verify](#build-and-verify). The beta executable is unsigned.
2. **Choose storage.** Open **Storage Manager**. Select a drive and click **Use drive**, or choose **Browse** for a writable folder. Confirm creation of `AI_MODEL_VAULT` or open an existing vault. The app remembers your last selection.
3. **Find a model.** Open **Discover Models**. Search for a name or enter a Hugging Face repository ID such as `TheBloke/KafkaLM-70B-German-V0.1-GGUF` and choose **Details**. You can inspect files without downloading them.
4. **Choose a variant.** Filter by filename, format, quantization or maximum size. Select a row to inspect the required files. Compare their combined size with available space, then click **Queue** and confirm. A merge needs additional space for the output.
5. **Check the result.** Follow progress in **Downloads**. After completion, select the row and click **Verify**. Open **My Vault** and double-click a model to view its metadata or open its folder.

**Tip** — Hover over an icon for its full action name. The activity strip shows when a scan, refresh, search, verification or merge is in progress. **Activity Logs** lists timestamped events and errors.

## Screenshots

These screenshots use a demo library and simulated transfers. Select an image to see it at full size.

[![Green Phosphor dashboard showing disk usage, transfer speed and network download speed](docs/screenshots/dashboard.png)](docs/screenshots/dashboard.png)

| Downloads · Ice Blue | My Vault · Amber Terminal |
| --- | --- |
| [![Download queue showing active, paused and completed transfers](docs/screenshots/downloads.png)](docs/screenshots/downloads.png) | [![Model library showing formats, sizes, integrity checks and favorites](docs/screenshots/library.png)](docs/screenshots/library.png) |

## Dashboard

The dashboard summarizes local model count, model storage, active transfers, free space, disk utilization and recent library activity. Hover over the free-space readout for the exact byte count. Space refreshes after partial-file deletion and periodically while the vault is connected.

| Live meter | What it measures | Animation |
| --- | --- | --- |
| Transfer speed | Combined speed of active MODEL VAULT downloads | Right to left |
| Network download | Incoming traffic across the computer’s network adapters, including other apps | Top to bottom |

Both meters report bytes per second. They animate slowly at idle and accelerate independently. An em dash means the network meter is waiting for a sample. Other network activity can make the two readings differ.

## Find a model

### Discover Models

| Source | What you can do |
| --- | --- |
| Hugging Face | Search, sort, page through cached results, inspect model cards and download files pinned to a repository revision. |
| GitHub Releases | Enter `owner/repository` and click **Search** for assets from the latest published release. Keyword searches open GitHub in your browser. |
| Direct HTTPS | Queue one permanent file URL using **Downloads → + URL**. Redirects are resolved again on each attempt. |
| ModelScope and Ollama Library | Open the provider’s search in your browser. |

For Hugging Face, filter by owner, tag, format, parameter range (for example `min:7B,max:9B`), capability, license or documented country of origin. Sort by downloads, likes or last update. Double-click a result to see its variants. Preferred formats and quantizations appear first.

Standard numbered GGUF and Safetensors sets queue together. Safetensors groups include recognized configuration and tokenizer files from the same directory. **Use repository discovery for split files.** A direct URL queues only the named file.

For gated repositories, obtain publisher access and save a Hugging Face read token in **Settings**. The app uses the OS keyring. Choose **Remove token** to clear it. Avoid credentials and temporary signed links in direct URLs. The queue stores source URLs.

### Abliterated Models

The ladybug tab combines editable keyword presets, family filters and saved Hugging Face repositories. Select a curated source and click **Inspect** to review its model card. Customize the presets and repository IDs in **Settings**, then restart the app.

A keyword match alone does not establish how a model was modified. Inventory classification depends on available metadata or documentation. Missing provenance appears as **Unknown**. Review the publisher’s description and license before use.

## Manage downloads

Each row shows the file, status, progress, bytes transferred, speed, estimated time remaining, retries and source. Live updates preserve your selection and scroll position.

| Action | Effect |
| --- | --- |
| **Pause** / **Resume** | Keep partial data, continue a paused transfer or retry a failed one. |
| **Pause all** / **Resume all** | Control eligible transfers in the current vault. |
| **↑** | Raise the selected job’s queue priority. |
| **Cancel** | Stop the job. When prompted, choose **No** to keep the partial file or **Yes** to delete it. |
| **Remove** | After confirmation, delete the queue entry and its partial file. A completed model stays on disk. |
| **Folder** / **Copy URL** | Open the destination directory or copy the source link. |
| **Verify** | Recalculate a completed file’s SHA-256 and compare it with the publisher checksum or saved local digest. |

If a transfer is running, the app may pause it first. Wait for **Paused**, then repeat the requested action. When closing the app, let it finish saving transfer progress before disconnecting storage.

### Recover an interrupted transfer

Downloads commit progress and SHA256 checkpoints to SQLite. Each resume reads the saved prefix from disk, checks its fingerprint and requests the remaining bytes. For an abrupt process exit, any bytes after the durable checkpoint are compared with the source before appending. This can re-request a short uncommitted tail. Published model checksums are checked whenever supplied. A locally computed fingerprint documents what was received when a publisher checksum is unavailable.

A changed validator, bad range response or corrupted partial produces **Restart required**. Select **Resume** to review the confirmation before discarding partial bytes. A destination conflict preserves the existing file. Files are published after verification with a Windows rename that fails if another file already occupies the destination.

Interrupted network requests use bounded exponential backoff. Reconnect the original storage to resume waiting transfers. A vault UUID and volume identity allow rediscovery after a drive-letter change. Use **Browse** if the vault was also renamed or moved.

## Multipart GGUF

Select a variant in the repository view to see the required parts, combined download size and available storage. Each part resumes independently. Requeuing a set checks existing files and downloads missing or incomplete parts without overwriting completed files.

| File type | How MODEL VAULT handles it |
| --- | --- |
| Single GGUF | Downloads and verifies one file. No merge is needed. |
| Legacy byte splits | Joins alphabetic or numbered pieces in order, then checks the reconstructed GGUF layout and combined byte fingerprint. |
| Native GGUF shards | Checks split metadata, tensor counts and unique tensor names. Uses the bundled `llama-gguf-split` utility to merge and compares tensor shapes, types and payload fingerprints with the originals. |

**Keep native shards** if your inference engine supports them. Automatic merging is off by default. Native shards contain individual GGUF headers and cannot be joined by simple byte concatenation.

**Create one file** by selecting a complete set in **My Vault** and choosing **Merge GGUF**. The app checks disk space first. Follow the progress indicator, use **Stop merge** to cancel, or select **Merge GGUF** again to retry after correcting an error. To automate this for future downloads, enable **Settings → Merge completed GGUF downloads and retain source shards**.

The app retains original parts and publishes validated output under `models/GGUF/merged/`. The index links the source parts and merged path, including available URLs, quantization, checksums and status.

[KafkaLM legacy split documentation](https://huggingface.co/TheBloke/KafkaLM-70B-German-V0.1-GGUF) · [llama.cpp native merge documentation](https://github.com/ggml-org/llama.cpp/tree/master/tools/gguf-split) · [Bundled CPU utility release](https://github.com/ggml-org/llama.cpp/releases/tag/b13833)

## My Vault

Filter by model name, format or tag, or enable **Favorites**. Use **Notes & tags** to annotate a record. Double-click a row or choose **Details** to review availability, integrity, source information and hardware estimates. From there you can toggle a favorite, verify files, open the folder, copy the path or export the selected record as JSON.

The scanner recognizes GGUF, Safetensors, GGML, ONNX, supported PyTorch archives (`.bin`, `.pt`, `.pth`) and Ollama manifests. Detection and metadata depth vary by format. The scanner reads headers and configuration without running the model.

### Hardware estimates

Model details show detected CPU, RAM, graphics driver names and dedicated memory where exposed by Windows. Memory estimates use weight size, runtime overhead and a KV-cache allowance at up to 4,096 tokens. The details record identifies whether architecture dimensions or a fallback allowance supplied that estimate. Actual memory usage depends on runtime, batch size, backend and context. Compatibility indicators are advisory.

## Storage Manager

Use **Refresh devices** to detect mounted drives and **Switch** to reopen a saved library. A folder selection scans recursively. A drive selection checks the vault and common model locations. Choose **Scan drive** for a broader search, or **Scan library** to refresh the normal scope.

Scans index existing files in place, recognize weight maps and shards, cache unchanged file information and fingerprint same-size candidates for duplicate reporting. Missing paths remain in the inventory. **Stop scan** keeps the last committed inventory available.

### What moves with the vault?

| Location | Contents |
| --- | --- |
| `AI_MODEL_VAULT/models/` | Default download directory, organized by format and repository. |
| `AI_MODEL_VAULT/models/GGUF/merged/` | Validated GGUF merge outputs. |
| `AI_MODEL_VAULT/downloads/incomplete/` | Partial downloads. |
| `AI_MODEL_VAULT/database/vault.db` | Portable SQLite library. |
| `AI_MODEL_VAULT/index.json` and `index.csv` | Automatically refreshed inventory exports. |
| `%LOCALAPPDATA%\MODEL VAULT\state.db` | Windows profile’s job queue, checkpoints, preferences, search cache and activity history. |

**Moving to another computer?** Copy the whole vault and preserve the relative locations of files indexed outside it. A second PC can open the inventory and see partial files. Full transfer recovery depends on the originating Windows profile. Back up both the vault and local state before migrating.

## Settings

Choose **Save** to apply changes. New discovery presets and saved sources appear at the next launch.

| Area | Controls and defaults |
| --- | --- |
| Appearance | Green Phosphor, Amber Terminal or Ice Blue. Font size 8–20 pt, startup sequence, optional CRT scanlines and electrical click sound. |
| Downloads | 1–8 simultaneous transfers (default 2), speed limit per transfer in KiB/s (0 means unlimited), retry attempts (default 4) and automatic resume on startup. |
| Files | Download folder relative to the vault, optional disk re-read after completion (on by default) and automatic GGUF merging (off by default). |
| Discovery | Default provider, preferred format, preferred quantization (default `Q4_K_M`), keyword presets, saved repositories and Hugging Face token. |
| Maintenance | Automatic storage scans, library refresh interval (15 minutes), search cache lifetime (12 hours) and activity log retention (30 days). |

## Troubleshooting

- **No devices appear.** Click the refresh icon or browse to a writable mounted folder. Device type reports Windows' fixed/removable classification. Some external SSDs report as fixed.
- **Access denied during vault creation.** Choose a writable folder on the intended drive. An existing nonempty directory without a valid vault marker is preserved.
- **HTTP 401 or 403.** Check the repository's access terms and saved token. For a direct URL, use a public permanent file endpoint.
- **Search unavailable.** Check **Activity Logs** for errors. You can still browse local models and previously cached Hugging Face results.
- **Insufficient space or FAT32 limit.** Make room on the selected volume or create another vault explicitly. FAT32 limits a single file to less than 4 GiB.
- **SHA256 mismatch or invalid header.** Inspect the source and model details before restarting. A header scan validates selected structural properties. A trusted source checksum provides stronger end-to-end verification.
- **Unknown metadata.** Coverage depends on repository declarations and local headers. An available country filter may return no results where publishers supply no documented origins.
- **Launch from source fails.** Run install.bat, then run .venv\Scripts\python.exe main.py from a console to see startup diagnostics.

## Build and verify

For a source installation, use Windows x64 with Python 3.12 or newer and the Windows Python launcher. Development used Python 3.14. From the project root in PowerShell, run the following commands to install dependencies in `.venv` and launch the app.

```powershell
.\install.bat
.\run.bat
```

Run `.\build.bat` to create **dist\MODEL VAULT.exe** with PyInstaller. The executable is a single-file, unsigned Windows build. Packaging and extraction use temporary disk space. Model weights use the selected destination.

From the project directory, run the automated checks in PowerShell.

~~~powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
$process = Start-Process -FilePath '.\dist\MODEL VAULT.exe' -ArgumentList '--self-test' -Wait -PassThru
$process.ExitCode
~~~

The packaged self-test opens a temporary vault, exercises the Qt startup, checks provider imports and verifies inventory generation. A zero exit code indicates success. The transfer tests use loopback HTTP and generated data. They exercise a severed connection, actual process termination, changed validators, refused ranges, corrupted data, simulated storage removal, storage remapping and file preservation. Physical hot unplugging and a full Windows reboot require hardware testing.

## License

MODEL VAULT's original code is licensed under the [GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`). This applies to the original MODEL VAULT code in [v1.1.0-beta.1](https://github.com/Ambuj-Singh/model-vault/tree/v1.1.0-beta.1) as well. Third-party components retain their own licenses.

### Bundled components

The Windows build includes the CPU version of the llama.cpp GGUF utility. See the bundled [llama.cpp license](tools/llama/LICENSE) and [LLVM OpenMP license](tools/llama/LICENSE-LLVM-OpenMP). Downloaded models have their own publisher terms.
