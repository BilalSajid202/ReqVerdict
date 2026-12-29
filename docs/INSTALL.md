# Offline installation

The bundle `reqverdict-<version>-offline.zip` contains everything except Python, VS Code and Docker. Build it on a connected computer with `python scripts/build_release.py --runner-image reqverdict-runner:3.12`.

## 1. Check the files

Compare the digest of the archive with the one that the publisher gave you separately. Then unpack it and check the content. Digests inside the archive detect damage. They do not prove who made it.

```powershell
Get-Content SHA256SUMS | ForEach-Object { $d, $f = $_ -split '  ', 2; if ((Get-FileHash $f).Hash -ne $d) { "CHANGED $f" } }
```

On Linux and macOS use `sha256sum -c SHA256SUMS` or `shasum -a 256 -c SHA256SUMS`.

## 2. Install the command line

Use Python 3.11 to 3.14. On Windows prefer the installer from python.org. Codex runs commands in a sandbox that cannot start Python from the Microsoft Store, so its skills would report "unverified". Put the environment outside the projects that you check, so that a project cannot replace the program.

```powershell
python -m venv C:\Tools\reqverdict
```

```powershell
C:\Tools\reqverdict\Scripts\python -m pip install --no-index --find-links wheels --require-hashes -r requirements.lock
```

```powershell
C:\Tools\reqverdict\Scripts\reqverdict --version
```

Add the `Scripts` folder (`bin` on Linux and macOS) to `PATH`, or use the full path.

## 3. Prepare the isolated runner

This step is needed only for `container` profiles. If the bundle contains `runner-image/image.tar`, load it:

```powershell
docker load --input runner-image/image.tar
```

Otherwise build the image on a connected computer and transfer it with `docker save`:

```powershell
docker build --tag reqverdict-runner:3.12 runner-image
```

If your project needs other packages, build your own image that starts with `FROM reqverdict-runner:3.12`. ReqVerdict never downloads an image.

## 4. Install the VS Code extension

```powershell
code --install-extension reqverdict-vscode-<version>.vsix
```

If `reqverdict` is not on `PATH`, set **ReqVerdict: Core Path** to its absolute path. Install the extension and the core from the same bundle.

## 5. Install the agent skills

Run `reqverdict skills install` inside a project. The folder `skills/` of the bundle has the same files for manual review.

## Remove

Uninstall the extension and delete the environment folder. Approvals and evidence are in `.reqverdict` in your home folder, or in `REQVERDICT_HOME`. Delete that folder only if you no longer need any record.
