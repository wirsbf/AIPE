#!/usr/bin/env python3
"""GNOME workbench for the AIPE Linux sandbox exercises."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import mkdtemp
import threading

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk


CASES = (
    ("auto", "自动诊断与试修", "选择测试镜像，工作台会根据启动证据识别故障并试修。", None),
    ("grub", "GRUB 内核路径错误", "检查内核路径，并核对安装的内核和 initrd。", "grub.cfg.diff"),
    ("fstab", "fstab 必需挂载缺失", "核对失败的挂载项和测试盘上的文件系统 UUID。", "fstab.diff"),
    ("initramfs", "initramfs 找不到根分区", "核对内核启动参数和 GPT 根分区标识。", "grub.cfg.diff"),
)
OFFLINE, QWEN, DEEPSEEK = range(3)
STAGES = ("复现故障", "应用试修", "二次启动", "复核基础镜像")
CSS = b"""
.workbench { padding: 24px; }
.case-card, .stage-card {
  border: 1px solid alpha(@window_fg_color, .15);
  background: alpha(@window_fg_color, .045);
  border-radius: 14px;
  padding: 14px;
}
.terminal {
  background: @view_bg_color;
  border: 1px solid alpha(@window_fg_color, .15);
  border-radius: 12px;
}
.terminal text { padding: 10px; }
"""


def label(text, *classes):
    widget = Gtk.Label(label=text, xalign=0, wrap=True)
    for css_class in classes:
        widget.add_css_class(css_class)
    return widget


def text_panel(text):
    panel = Gtk.ScrolledWindow(min_content_height=170, vexpand=True)
    panel.add_css_class("terminal")
    view = Gtk.TextView(editable=False, cursor_visible=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
    view.set_left_margin(14)
    view.set_right_margin(14)
    view.set_top_margin(12)
    view.set_bottom_margin(12)
    view.get_buffer().set_text(text)
    panel.set_child(view)
    return panel, view


class Workbench(Adw.ApplicationWindow):
    def __init__(self, app, fixture_dir):
        super().__init__(application=app, title="AIPE 启动修复", default_width=1024, default_height=720)
        self.fixture_dir = fixture_dir
        self.running = False
        self.sources = {}
        self.result = None

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        self.set_content(toolbar)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        page.add_css_class("workbench")
        viewport = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        viewport.set_child(page)
        toolbar.set_content(viewport)
        page.append(label("Linux 启动修复", "title-1"))

        choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        choices.add_css_class("case-card")
        page.append(choices)
        top = Gtk.Box(spacing=12)
        choices.append(top)
        self.cases = Gtk.DropDown.new_from_strings([item[1] for item in CASES])
        self.cases.set_hexpand(True)
        self.cases.connect("notify::selected", self.change_case)
        top.append(self.cases)
        self.choose = Gtk.Button(label="选择测试镜像")
        self.choose.connect("clicked", self.choose_image)
        top.append(self.choose)
        self.start = Gtk.Button(label="运行 Agent 验证")
        self.start.add_css_class("suggested-action")
        self.start.connect("clicked", self.start_run)
        top.append(self.start)
        self.description = label("")
        choices.append(self.description)
        self.image_label = label("", "dim-label", "caption")
        choices.append(self.image_label)
        inference = Gtk.Box(spacing=12)
        choices.append(inference)
        inference.append(label("诊断方式"))
        self.provider = Gtk.DropDown.new_from_strings(["内置规则（离线）", "本地 Qwen3", "DeepSeek 云端"])
        if (fixture_dir / "agent-model/model.gguf").is_file() or os.environ.get("AIPE_AGENT_BASE_URL"):
            self.provider.set_selected(QWEN)
        self.provider.connect("notify::selected", self.change_case)
        inference.append(self.provider)
        self.api_key = Gtk.PasswordEntry(placeholder_text="DeepSeek API Key", hexpand=True)
        self.api_key.connect("changed", self.update_case)
        inference.append(self.api_key)

        stages = Gtk.Box(spacing=10, homogeneous=True)
        page.append(stages)
        self.stages = []
        for name in STAGES:
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            card.add_css_class("stage-card")
            card.append(label(name, "heading"))
            state = label("待运行", "dim-label", "caption")
            card.append(state)
            stages.append(card)
            self.stages.append(state)

        output_header = Gtk.Box(spacing=10)
        page.append(output_header)
        self.stack = Gtk.Stack(vexpand=True)
        switch = Gtk.StackSwitcher(stack=self.stack)
        output_header.append(switch)
        spacer = Gtk.Box(hexpand=True)
        output_header.append(spacer)
        self.results = Gtk.Button(label="打开结果目录", sensitive=False)
        self.results.connect("clicked", self.open_results)
        output_header.append(self.results)
        self.status = label("就绪", "heading")
        output_header.append(self.status)
        logs, self.log_view = text_panel("")
        diff, self.diff_view = text_panel("完成试修后在这里查看配置差异。")
        audit, self.audit_view = text_panel("运行此用例后查看诊断证据和试修方案。")
        self.stack.add_titled(logs, "log", "运行记录")
        self.stack.add_titled(diff, "diff", "修复差异")
        self.stack.add_titled(audit, "agent", "Agent 记录")
        page.append(self.stack)
        self.connect("close-request", lambda _window: self.running)
        self.update_case()

    def selected_case(self):
        return CASES[self.cases.get_selected()]

    def fixture(self, case):
        return self.sources.get(case, self.fixture_dir / f"{case}-fixture.qcow2")

    def update_case(self, *_args):
        case, _, description, _ = self.selected_case()
        source = self.fixture(case)
        provider = self.provider.get_selected()
        cloud = provider == DEEPSEEK
        self.api_key.set_visible(cloud)
        self.start.set_label("开始诊断与试修" if provider == OFFLINE else "运行 Agent 验证")
        self.stack.get_page(self.stack.get_child_by_name("agent")).set_title(
            "诊断记录" if provider == OFFLINE else "Agent 记录"
        )
        self.description.set_label(description)
        self.image_label.set_label(
            f"测试镜像 · {source.name}" if source.is_file() else "请选择该用例对应的 qcow2 测试镜像。"
        )
        has_provider = not cloud or bool(self.api_key.get_text().strip())
        self.start.set_sensitive(source.is_file() and has_provider and not self.running)

    def reset_output(self):
        self.results.set_sensitive(False)
        self.result = None
        self.stack.set_visible_child_name("log")
        self.log_view.get_buffer().set_text("")
        self.diff_view.get_buffer().set_text("完成试修后在这里查看配置差异。")
        self.audit_view.get_buffer().set_text("运行此用例后查看诊断证据和试修方案。")
        for stage in self.stages:
            stage.set_label("待运行")

    def change_case(self, *_args):
        self.reset_output()
        self.status.set_label("就绪")
        self.update_case()

    def choose_image(self, _button):
        case = self.selected_case()[0]
        dialog = Gtk.FileDialog(title="选择 qcow2 测试镜像")
        image_filter = Gtk.FileFilter(name="qcow2 测试镜像")
        image_filter.add_pattern("*.qcow2")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(image_filter)
        dialog.set_filters(filters)

        def chosen(widget, result):
            try:
                selected = widget.open_finish(result).get_path()
            except GLib.Error:
                return
            if selected:
                self.sources[case] = Path(selected)
                self.update_case()

        dialog.open(self, None, chosen)

    def start_run(self, _button):
        case, _, _, diff_name = self.selected_case()
        source = self.fixture(case)
        if self.running or not source.is_file():
            return
        environment = os.environ.copy()
        provider = self.provider.get_selected()
        if provider == DEEPSEEK:
            key = self.api_key.get_text().strip()
            if not key:
                return
            environment.update(
                AIPE_AGENT_BASE_URL="https://api.deepseek.com",
                AIPE_AGENT_MODEL="deepseek-flash",
                AIPE_AGENT_API_KEY=key,
            )
        self.running = True
        self.cases.set_sensitive(False)
        self.provider.set_sensitive(False)
        self.api_key.set_sensitive(False)
        self.choose.set_sensitive(False)
        self.start.set_sensitive(False)
        self.reset_output()
        self.status.set_label("正在准备测试镜像")
        self.diff_view.get_buffer().set_text("正在等待试修差异。")
        self.audit_view.get_buffer().set_text("正在等待诊断记录。")
        threading.Thread(
            target=self.run_case, args=(case, source, diff_name, environment, provider != OFFLINE), daemon=True,
        ).start()

    def run_case(self, case, source, diff_name, environment, use_agent):
        result = None
        passed = False
        changes = ""
        audit = ""
        try:
            state = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state")) / "aipe"
            state.mkdir(parents=True, exist_ok=True)
            result = Path(mkdtemp(prefix=f"{case}-", dir=state))
            image = result / "fixture.qcow2"
            shutil.copyfile(source, image)
            image.chmod(0o444)
            installed = shutil.which("aipe-linux-mvp")
            engine = [installed] if installed else [
                sys.executable, str(Path(__file__).resolve().parents[1] / "qemu-sandbox/linux_mvp.py"),
            ]
            command = [*engine, "--case", case]
            if use_agent:
                command.append("--agent")
            command.extend((str(image), str(result / "run")))
            with (result / "workbench.log").open("w") as log, subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", env=environment,
            ) as worker:
                seen_pass = False
                seen_tools = False
                seen_boot = False
                for line in worker.stdout:
                    log.write(line)
                    seen_pass |= line.strip() == f"AIPE_{case.upper()}_MVP_PASS"
                    seen_tools |= line.strip() == "AIPE_AGENT_TOOLS_COMPLETE"
                    seen_boot |= line.strip() == "AIPE_AGENT_BOOT_VERIFIED"
                    GLib.idle_add(self.append_output, line)
                passed = worker.wait() == 0 and seen_pass and (not use_agent or (seen_tools and seen_boot))
            run = result / "run"
            diff = run / diff_name if diff_name else next(run.glob("*.diff"), None)
            if diff and diff.is_file():
                changes = diff.read_text(errors="replace")
            trace = run / ("agent.jsonl" if use_agent else "inspection.json")
            if trace.is_file():
                audit = trace.read_text(errors="replace")
        except OSError as error:
            GLib.idle_add(self.append_output, f"{error}\n")
        GLib.idle_add(self.finish_run, result, passed, changes, audit)

    def append_output(self, line):
        buffer = self.log_view.get_buffer()
        buffer.insert(buffer.get_end_iter(), line)
        self.log_view.scroll_to_iter(buffer.get_end_iter(), 0, False, 0, 0)
        if line.startswith("Booting broken"):
            self.stages[0].set_label("运行中")
            self.status.set_label("正在复现故障")
        elif line.startswith("broken:"):
            self.stages[0].set_label("已复现")
            self.stages[1].set_label("运行中")
            self.status.set_label("正在应用试修")
        elif line.startswith("[Agent] Requesting"):
            self.status.set_label("Agent 诊断中")
        elif line.startswith("[Agent] Inspected"):
            self.status.set_label("Agent 正在提交试修")
        elif line.startswith("Booting repaired"):
            self.stages[1].set_label("已应用")
            self.stages[2].set_label("运行中")
            self.status.set_label("正在验证二次启动")
        elif line.startswith("repaired:"):
            self.stages[2].set_label("已启动")
            self.stages[3].set_label("运行中")
            self.status.set_label("正在复核基础镜像")
        elif line.startswith("Base SHA-256 unchanged:"):
            self.stages[3].set_label("哈希一致")
        return GLib.SOURCE_REMOVE

    def finish_run(self, result, passed, changes, audit):
        self.running = False
        self.result = result
        self.cases.set_sensitive(True)
        self.provider.set_sensitive(True)
        self.api_key.set_sensitive(True)
        self.choose.set_sensitive(True)
        self.results.set_sensitive(result is not None)
        self.update_case()
        if passed:
            self.status.set_label("验证通过")
        else:
            self.status.set_label("验证失败")
            for stage in self.stages:
                if stage.get_label() == "运行中":
                    stage.set_label("失败")
        self.diff_view.get_buffer().set_text(changes or "本次运行没有生成配置差异。")
        self.audit_view.get_buffer().set_text(audit or "本次运行未生成诊断记录。")
        return GLib.SOURCE_REMOVE

    def open_results(self, _button):
        if self.result:
            Gio.AppInfo.launch_default_for_uri(self.result.as_uri())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures-dir", type=Path, default=Path("/run/aipe-fixtures"))
    args = parser.parse_args()
    app = Adw.Application(application_id="io.github.wirsbf.AIPE")
    run_action = Gio.SimpleAction.new("run", None)

    def run_selected(*_args):
        window = app.get_active_window()
        if window:
            window.start_run(None)

    run_action.connect("activate", run_selected)
    app.add_action(run_action)
    app.set_accels_for_action("app.run", ["<Control>Return"])

    def activate(application):
        if not application.get_active_window():
            css = Gtk.CssProvider()
            css.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )
            Workbench(application, args.fixtures_dir).present()
        else:
            application.get_active_window().present()

    app.connect("activate", activate)
    return app.run(sys.argv[:1])


if __name__ == "__main__":
    sys.exit(main())
