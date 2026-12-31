import re
import shutil
from pathlib import Path
from urllib.parse import unquote, urlsplit

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
)

from . import providers
from .downloads import stable_url
from .storage import human
from .widgets import button, fill, label, line, table


class Discovery:
    def discover_page(self, abl):
        layout = self.page("Abliterated Models" if abl else "Discover Models")
        query = QLineEdit()
        query.setPlaceholderText("Search by repository, family or model name")
        preset = QComboBox()
        preset.setEditable(True)
        preset.addItems(self.db.get("keywords", providers.PRESETS))
        family = QComboBox()
        family.setEditable(True)
        family.addItems(
            [
                "All families",
                "Llama",
                "Qwen",
                "Mistral",
                "Gemma",
                "DeepSeek",
                "Phi",
                "Mixtral",
                "Yi",
            ]
        )
        if abl:
            line(layout, label("Keyword"), preset, label("Family"), family)
        provider = QComboBox()
        provider.addItems(["Hugging Face", *providers.CATALOGS, "Direct HTTPS"])
        if not abl:
            provider.setCurrentText(self.db.get("provider", "Hugging Face"))
        sort = QComboBox()
        sort.addItems(["downloads", "likes", "lastModified"])
        owner = QLineEdit()
        owner.setPlaceholderText("Repository owner")
        tag = QLineEdit()
        tag.setPlaceholderText("Tag, license or format")
        parameters = QLineEdit()
        parameters.setPlaceholderText("Parameters, e.g. min:7B,max:9B")
        capability = QLineEdit()
        capability.setPlaceholderText("Capability, e.g. text-generation")
        license_field = QLineEdit()
        license_field.setPlaceholderText("License, e.g. apache-2.0")
        origin = QLineEdit()
        origin.setPlaceholderText("Country of origin")
        if not abl:
            line(layout, provider, query)
        else:
            line(layout, query)
        line(layout, owner, tag, parameters, sort)
        line(layout, capability, license_field, origin)
        result = table(["Repository", "Downloads", "Likes", "Task", "Updated"])
        state = {"page": 0, "items": [], "request": 0}
        note = label("Search or enter owner/repository.", "hint")
        note.setWordWrap(True)

        def search(delta=0):
            state["page"] = max(0, state["page"] + delta) if delta else 0
            text = query.text().strip()
            if provider.currentText() == "GitHub Releases" and re.fullmatch(
                r"[\w.-]+/[\w.-]+", text
            ):
                self.task(
                    "Reading release assets",
                    lambda: providers.github_release(text),
                    lambda pair: self.repo_dialog(text, *pair),
                )
                return
            if provider.currentText() in providers.CATALOGS:
                QDesktopServices.openUrl(
                    QUrl(providers.catalog_url(provider.currentText(), text))
                )
                return
            if provider.currentText() == "Direct HTTPS":
                self.direct(text)
                return
            if abl:
                text = " ".join(
                    filter(
                        None,
                        [
                            preset.currentText(),
                            family.currentText() if family.currentIndex() != 0 else "",
                            text,
                        ],
                    )
                )
            state["request"] += 1
            request = state["request"]
            tags = [
                s
                for s in (
                    tag.text().strip(),
                    capability.text().strip(),
                    "license:" + license_field.text().strip()
                    if license_field.text().strip()
                    else "",
                )
                if s
            ]
            args = (
                self.db,
                text,
                sort.currentText(),
                state["page"],
                owner.text().strip(),
                tags,
                parameters.text().strip(),
            )
            country = origin.text().strip().casefold()

            def loaded(pair):
                if request != state["request"]:
                    return
                items, source = pair
                if country:
                    items = [
                        r
                        for r in items
                        if r.get("country", "Unknown").casefold() == country
                    ]
                state["items"] = items
                fill(
                    result,
                    [
                        (
                            r["name"],
                            r["downloads"],
                            r["likes"],
                            r["task"],
                            r["updated"][:10],
                        )
                        for r in items
                    ],
                )
                note.setText(
                    f"{source}   /   Page {state['page'] + 1}   /   {len(items)} results"
                    + (
                        "   /   Country filters require documented origin."
                        if country
                        else ""
                    )
                )

            self.task("Searching repositories", lambda: providers.search(*args), loaded)

        def detail():
            selected = result.currentRow()
            repo = (
                state["items"][selected]["name"]
                if 0 <= selected < len(state["items"])
                else query.text().strip()
            )
            self.open_repo(repo)

        query.returnPressed.connect(search)
        result.cellDoubleClicked.connect(lambda *_: detail())
        line(
            layout,
            button("Search", search, True),
            button("Inspect repository", detail),
            button("Previous", lambda: search(-1)),
            button("Next", lambda: search(1)),
        )
        if abl:
            curated = QComboBox()
            curated.addItems(self.db.get("sources", list(providers.SOURCES)))
            line(
                layout,
                label("Saved sources"),
                curated,
                button("Inspect source", lambda: self.open_repo(curated.currentText())),
            )
        layout.addWidget(note)
        layout.addWidget(result)
        provider.currentTextChanged.connect(
            lambda n: note.setText(
                "Enter owner/repository for latest release assets, or keywords for website discovery."
                if n == "GitHub Releases"
                else "Discovery through the provider website."
                if n in providers.CATALOGS
                else "Enter a permanent HTTPS model file URL."
                if n == "Direct HTTPS"
                else "Repository search and file downloads."
            )
        )
        return layout

    def open_repo(self, repo):
        repo = repo.removeprefix("https://huggingface.co/").strip("/")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            return self.notice("Select a result or enter an owner/repository ID.")
        self.task(
            "Reading repository metadata",
            lambda: providers.repository(repo),
            lambda pair: self.repo_dialog(repo, *pair),
        )

    def repo_dialog(self, repo, meta, files):
        dlg = QDialog(self)
        dlg.setWindowTitle(repo)
        dlg.resize(850, 620)
        layout = QVBoxLayout(dlg)
        layout.addWidget(label(repo, "brand"))
        details = QPlainTextEdit()
        details.setReadOnly(True)
        details.setPlainText(
            "\n".join(
                f"{k.replace('_', ' ').title()}    {v}"
                for k, v in meta.items()
                if k != "model_card"
            )
            + "\n\n"
            + meta["model_card"]
        )
        layout.addWidget(details)
        groups = providers.variants(files)
        names = list(groups)
        preferred = self.db.get("preferred_format", "GGUF").lower()
        quant = self.db.get("preferred_quant", "Q4_K_M").lower()
        names.sort(
            key=lambda n: (
                not n.lower().endswith("." + preferred),
                quant not in n.lower(),
                n.casefold(),
            )
        )
        t = table(["Available variant", "Parts", "Download size", "Local"])
        filter_text = QLineEdit()
        filter_text.setPlaceholderText("Filter filenames, formats or quantizations")
        max_size = QSpinBox()
        max_size.setRange(0, 100000)
        max_size.setSpecialValueText("Any size")
        max_size.setSuffix(" GiB max")
        line(layout, filter_text, max_size)
        choices = []

        def filter_variants():
            choices[:] = [
                n
                for n in names
                if filter_text.text().casefold() in n.casefold()
                and (
                    not max_size.value()
                    or all(x.get("size") is not None for x in groups[n])
                    and sum(x["size"] for x in groups[n]) <= max_size.value() * 1024**3
                )
            ]
            fill(
                t,
                [
                    (
                        n,
                        len(groups[n]),
                        human(sum(x["size"] or 0 for x in groups[n]))
                        if all(x.get("size") is not None for x in groups[n])
                        else "Unknown",
                        "Available"
                        if self.root
                        and all(
                            any(
                                Path(f["path"])
                                .as_posix()
                                .endswith("/" + repo + "/" + x["file"])
                                and f["present"]
                                for r in self.models
                                for f in r["files"]
                            )
                            for x in groups[n]
                            if x.get("folder") != "SAFETENSORS"
                        )
                        else "—",
                    )
                    for n in choices
                ],
            )

        filter_text.textChanged.connect(filter_variants)
        max_size.valueChanged.connect(filter_variants)
        filter_variants()
        layout.addWidget(t)
        manifest = QPlainTextEdit()
        manifest.setReadOnly(True)
        manifest.setMaximumHeight(80)
        manifest.setPlaceholderText("Select a variant to inspect its required files.")
        layout.addWidget(manifest)

        def describe_set():
            index = t.currentRow()
            entries = groups[choices[index]] if 0 <= index < len(choices) else []
            manifest.setPlainText(
                "\n".join(f"{x['file']}    {human(x.get('size'))}" for x in entries)
            )

        t.itemSelectionChanged.connect(describe_set)
        layout.addWidget(
            label(
                "Available storage   "
                + (
                    human(shutil.disk_usage(self.root).free)
                    if self.connected()
                    else "No vault connected"
                ),
                "hint",
            )
        )
        if names:
            t.selectRow(0)
            describe_set()

        def queue():
            if not self.connected():
                return self.notice("Select a connected vault in Storage Manager first.")
            if t.currentRow() < 0:
                return self.notice("Select a variant.")
            group = groups[choices[t.currentRow()]]
            size = (
                human(sum(f["size"] for f in group))
                if all(f.get("size") is not None for f in group)
                else "Unknown"
            )
            if self.ask(
                f"Queue {len(group)} file(s) for {repo} on {self.root}?\nCombined size: {size}   Available: {human(shutil.disk_usage(self.root).free)}"
            ):
                self.engine.enqueue(self.vault, group, root=self.root)
                if any(f.get("meta", {}).get("multipart") for f in group):
                    self.scan()
                dlg.accept()
                self.navigate("Downloads")

        line(
            layout,
            button("Queue selected variant", lambda: self.safe(queue), True),
            button(
                "View source",
                lambda: QDesktopServices.openUrl(QUrl(meta["repository"])),
            ),
            button("Close", dlg.reject),
        )
        dlg.exec()

    def direct(self, url=""):
        from PySide6.QtWidgets import QInputDialog

        if not self.connected():
            return self.notice("Select a connected vault in Storage Manager first.")
        if not url:
            url, ok = QInputDialog.getText(
                self, "Direct download", "Permanent HTTPS model URL"
            )
            if not ok:
                return
        stable_url(url)
        file = unquote(urlsplit(url).path.split("/")[-1])
        from .multipart import identify
        from .scanner import EXT

        if identify(file):
            raise ValueError(
                "Inspect the repository to select the complete GGUF shard set."
            )

        if Path(file).suffix.lower() not in EXT:
            raise ValueError("Choose a supported model file.")
        if self.ask(f"Download {file} to {self.root}?"):
            self.engine.enqueue(self.vault, [{"url": url, "file": file}])
            self.navigate("Downloads")
