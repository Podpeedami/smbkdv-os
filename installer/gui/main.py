#!/usr/bin/env python3
"""SMBKDV OS graphical installer frontend.

The GTK frontend inventories disks, gathers target configuration, requests
root-side preflight, and streams a typed installation request to the
separate privileged executor after exact-path confirmation.
"""

from __future__ import annotations

import sys
import subprocess
import json
import socket
import threading
import re
from pathlib import Path

try:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk, GLib, GdkPixbuf
except (ImportError, ValueError) as exc:
    raise SystemExit(
        "GTK 3 introspection bindings are required. "
        "Install python3-gi and gir1.2-gtk-3.0."
    ) from exc

from disk_inventory import Disk, inventory

BACKEND_DIR = Path(__file__).resolve().parent / "backend"
sys.path.insert(0, str(BACKEND_DIR))
from install_plan import InstallConfig, InstallPlanError, build_plan, validate_password

from network_discovery import discover_network_interfaces


PREFLIGHT_SOCKET = "/run/smbkdv-installer/installer.sock"
INSTALL_SOCKET = "/run/smbkdv-installer/install.sock"


def request_disk_preflight(disk: Disk) -> dict:
    identity = {
        "path": disk.path,
        "size_bytes": disk.size_bytes,
        "model": disk.model,
        "serial": disk.serial,
        "wwn": disk.wwn,
        "major_minor": disk.major_minor,
    }
    request = {"protocol": 1, "action": "preflight", "identity": identity}
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(8)
        client.connect(PREFLIGHT_SOCKET)
        client.sendall(json.dumps(request, separators=(",", ":")).encode("utf-8") + b"\n")
        response = bytearray()
        while len(response) <= 16 * 1024:
            chunk = client.recv(4096)
            if not chunk:
                break
            response.extend(chunk)
            if b"\n" in chunk:
                break
    if len(response) > 16 * 1024 or b"\n" not in response:
        raise ValueError("Installer preflight service returned an invalid response.")
    result = json.loads(bytes(response).split(b"\n", 1)[0].decode("utf-8", errors="replace"))
    if not result.get("ok"):
        raise ValueError(result.get("error", "Disk preflight was rejected."))
    return result




def request_install(disk: Disk, config: InstallConfig, confirmation: str, progress) -> dict:
    request = {
        "protocol": 1,
        "action": "install",
        "identity": {
            "path": disk.path,
            "size_bytes": disk.size_bytes,
            "model": disk.model,
            "serial": disk.serial,
            "wwn": disk.wwn,
            "major_minor": disk.major_minor,
        },
        "confirmation": confirmation,
        "config": {
            "hostname": config.hostname,
            "username": config.username,
            "timezone": config.timezone,
            "password_hash": config.user_password_hash,
            "locale": config.locale,
            "keyboard": config.keyboard,
            "boot_mode": config.boot_mode,
            "network_interface": config.network_interface,
            "network_mode": config.network_mode,
            "network_address": config.network_address,
            "network_gateway": config.network_gateway,
            "network_dns": config.network_dns,
        },
    }
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(3600)
        client.connect(INSTALL_SOCKET)
        client.sendall(json.dumps(request, separators=(",", ":")).encode("utf-8") + b"\n")
        pending = bytearray()
        while True:
            chunk = client.recv(4096)
            if not chunk:
                raise RuntimeError("Installer service disconnected before returning a result.")
            pending.extend(chunk)
            while b"\n" in pending:
                line, _, remainder = pending.partition(b"\n")
                pending = bytearray(remainder)
                message = json.loads(line.decode("utf-8", errors="replace"))
                if message.get("event") == "stage":
                    progress(int(message.get("percent", 0)),
                             message.get("message", message.get("stage", "Установка...")))
                elif "ok" in message:
                    if not message["ok"]:
                        raise RuntimeError(message.get("error", "Installation failed."))
                    return message


def format_size(value: int) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1000 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1000
    return f"{size:.1f} TB"


class InstallerWindow(Gtk.Window):
    def __init__(self) -> None:
        super().__init__(title="SMBKDV OS Installer")
        self.set_default_size(900, 600)
        self.set_border_width(24)
        self.selected: Disk | None = None

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self.add(root)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        logo_path = Path(__file__).resolve().parent / "logo-glossy.png"

        if logo_path.is_file():
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                str(logo_path), 220, 147, True
            )
            logo = Gtk.Image.new_from_pixbuf(pixbuf)
            logo.set_valign(Gtk.Align.CENTER)
            header.pack_start(logo, False, False, 0)

        brand = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        brand.set_valign(Gtk.Align.CENTER)

        title = Gtk.Label()
        title.set_markup("<span size='xx-large' weight='bold'>SMBKDV OS</span>")
        title.set_xalign(0)
        brand.pack_start(title, False, False, 0)

        tagline = Gtk.Label(label="Ваш домашний сервер")
        tagline.set_xalign(0)
        tagline.get_style_context().add_class("dim-label")
        brand.pack_start(tagline, False, False, 0)

        header.pack_start(brand, False, False, 0)
        root.pack_start(header, False, False, 0)

        subtitle = Gtk.Label(label="Choose the disk on which Debian and SMBKDV OS will be installed.")
        subtitle.set_xalign(0)
        root.pack_start(subtitle, False, False, 0)

        warning = Gtk.Label()
        warning.set_markup(
            "<span foreground='#b45309' weight='bold'>"
            "WARNING: The selected system disk will be erased. "
            "All other disks must remain untouched.</span>"
        )
        warning.set_xalign(0)
        warning.set_line_wrap(True)
        root.pack_start(warning, False, False, 0)

        self.store = Gtk.ListStore(str, str, str, str, bool, object)
        view = Gtk.TreeView(model=self.store)
        for index, heading in enumerate(("Device", "Capacity", "Model", "Status")):
            renderer = Gtk.CellRendererText()
            column = Gtk.TreeViewColumn(heading, renderer, text=index)
            column.set_resizable(True)
            column.set_expand(index == 2)
            view.append_column(column)
        view.get_selection().connect("changed", self.on_selection_changed)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.add(view)
        root.pack_start(scroll, True, True, 0)

        self.detail = Gtk.Label(label="Select an available disk to see its identity.")
        self.detail.set_xalign(0)
        self.detail.set_line_wrap(True)
        root.pack_start(self.detail, False, False, 0)

        self.confirm = Gtk.CheckButton(label="I understand that the selected disk will be completely erased.")
        self.confirm.set_sensitive(False)
        self.confirm.connect("toggled", self.on_confirm_toggled)
        root.pack_start(self.confirm, False, False, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        actions.set_halign(Gtk.Align.END)
        refresh = Gtk.Button(label="Refresh disks")
        refresh.connect("clicked", self.refresh_disks)
        actions.pack_start(refresh, False, False, 0)
        self.next_button = Gtk.Button(label="Continue")
        self.next_button.set_sensitive(False)
        self.next_button.connect("clicked", self.on_continue)
        actions.pack_start(self.next_button, False, False, 0)
        root.pack_start(actions, False, False, 0)

        self.view = view
        self.refresh_disks()

    def refresh_disks(self, *_args) -> None:
        self.store.clear()
        self.selected = None
        self.confirm.set_active(False)
        self.confirm.set_sensitive(False)
        self.next_button.set_sensitive(False)
        try:
            disks = inventory()
        except (OSError, ValueError) as exc:
            self.detail.set_text(f"Could not read disk inventory: {exc}")
            return

        for disk in disks:
            status = "Available" if disk.eligible else f"Blocked: {disk.reason}"
            self.store.append([
                disk.path, format_size(disk.size_bytes), disk.model or "Unknown model",
                status, disk.eligible, disk
            ])
        if not disks:
            self.detail.set_text("No disks were detected.")

    def on_selection_changed(self, selection) -> None:
        model, iterator = selection.get_selected()
        self.selected = model[iterator][5] if iterator else None
        eligible = bool(model[iterator][4]) if iterator else False
        self.confirm.set_active(False)
        self.confirm.set_sensitive(eligible)
        self.next_button.set_sensitive(False)
        if self.selected:
            disk = self.selected
            self.detail.set_text(
                f"{disk.path} | serial: {disk.serial or 'not reported'} | "
                f"transport: {disk.transport or 'unknown'} | {disk.reason}"
            )
        else:
            self.detail.set_text("Select an available disk to see its identity.")

    def on_confirm_toggled(self, checkbox) -> None:
        self.next_button.set_sensitive(bool(checkbox.get_active() and self.selected and self.selected.eligible))

    def on_continue(self, _button) -> None:
        disk = self.selected
        if not disk or not disk.eligible or not self.confirm.get_active():
            return

        dialog = Gtk.Dialog(
            title="Confirm installation",
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL,
        )
        dialog.set_default_size(560, 360)
        dialog.set_border_width(20)
        dialog.add_button("Back", Gtk.ResponseType.CANCEL)
        dialog.add_button("Configure installation", Gtk.ResponseType.ACCEPT)
        dialog.add_button("Close", Gtk.ResponseType.CANCEL)

        content = dialog.get_content_area()
        layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        content.pack_start(layout, True, True, 0)

        heading = Gtk.Label()
        heading.set_markup("<span size='x-large' weight='bold'>Review selected system disk</span>")
        heading.set_xalign(0)
        layout.pack_start(heading, False, False, 0)

        summary = Gtk.Label(
            label=(
                f"Device: {disk.path}\n"
                f"Capacity: {format_size(disk.size_bytes)}\n"
                f"Model: {disk.model or 'Unknown model'}\n"
                f"Serial: {disk.serial or 'Not reported'}\n"
                f"Transport: {disk.transport or 'Unknown'}"
            )
        )
        summary.set_xalign(0)
        summary.set_selectable(True)
        layout.pack_start(summary, False, False, 0)

        warning = Gtk.Label()
        warning.set_markup(
            "<span foreground='#b45309' weight='bold'>"
            "The selected disk is intended to be erased during installation. "
            "Every other disk must remain untouched.</span>"
        )
        warning.set_xalign(0)
        warning.set_line_wrap(True)
        layout.pack_start(warning, False, False, 0)

        status = Gtk.Label(
            label=(
                "The selected system disk will be erased during installation.\n"
                "All other disks and the Live installer medium are excluded."
            )
        )
        status.set_xalign(0)
        status.set_line_wrap(True)
        layout.pack_start(status, False, False, 0)

        dialog.show_all()
        response = dialog.run()
        dialog.destroy()
        if response == Gtk.ResponseType.ACCEPT:
            self.show_configuration(disk)

    def show_configuration(self, disk: Disk) -> None:
        dialog = Gtk.Dialog(title="Installation settings", transient_for=self, flags=Gtk.DialogFlags.MODAL)
        dialog.set_default_size(620, 560)
        dialog.set_border_width(20)
        dialog.add_button("Back", Gtk.ResponseType.CANCEL)
        dialog.add_button("Review plan", Gtk.ResponseType.ACCEPT)
        grid = Gtk.Grid(column_spacing=14, row_spacing=12)
        grid.set_margin_top(8)
        grid.set_margin_bottom(8)
        grid.set_margin_start(8)
        grid.set_margin_end(8)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroller.add(grid)
        dialog.get_content_area().pack_start(scroller, True, True, 0)

        def add_entry(row: int, label: str, value: str = "", secret: bool = False):
            caption = Gtk.Label(label=label)
            caption.set_xalign(0)
            entry = Gtk.Entry()
            entry.set_text(value)
            entry.set_visibility(not secret)
            entry.set_hexpand(True)
            grid.attach(caption, 0, row, 1, 1)
            grid.attach(entry, 1, row, 1, 1)
            return entry

        hostname = add_entry(0, "Computer name", "smbkdv")
        username = add_entry(1, "Administrator username", "admin")
        timezone = add_entry(2, "Time zone", "Europe/Berlin")
        password = add_entry(3, "Password (4+ characters)", secret=True)
        password_confirm = add_entry(4, "Repeat password", secret=True)

        locale_label = Gtk.Label(label="System language")
        locale_label.set_xalign(0)
        locale = Gtk.ComboBoxText()
        for value, label in (("en_US.UTF-8", "English"), ("de_DE.UTF-8", "Deutsch"), ("ru_RU.UTF-8", "Русский")):
            locale.append(value, label)
        locale.set_active_id("en_US.UTF-8")
        grid.attach(locale_label, 0, 5, 1, 1)
        grid.attach(locale, 1, 5, 1, 1)

        keyboard_label = Gtk.Label(label="Keyboard layout")
        keyboard_label.set_xalign(0)
        keyboard = Gtk.ComboBoxText()
        for value, label in (("us", "English (US)"), ("de", "Deutsch"), ("ru", "Русский")):
            keyboard.append(value, label)
        keyboard.set_active_id("us")
        grid.attach(keyboard_label, 0, 6, 1, 1)
        grid.attach(keyboard, 1, 6, 1, 1)

        network_label = Gtk.Label(label="Network configuration")
        network_label.set_xalign(0)
        network_mode = Gtk.ComboBoxText()
        network_mode.append("dhcp", "Automatic (DHCP)")
        network_mode.append("static", "Manual (Static IPv4)")
        network_mode.set_active_id("dhcp")
        grid.attach(network_label, 0, 7, 1, 1)
        grid.attach(network_mode, 1, 7, 1, 1)

        interface_label = Gtk.Label(label="Ethernet interface")
        interface_label.set_xalign(0)
        network_interface = Gtk.ComboBoxText()
        interfaces = discover_network_interfaces()
        for name in interfaces:
            network_interface.append(name, name)
        if interfaces:
            network_interface.set_active_id(interfaces[0])
        else:
            interface_label.set_text(
                "Ethernet interface (not detected — install without network)"
            )
        grid.attach(interface_label, 0, 8, 1, 1)
        grid.attach(network_interface, 1, 8, 1, 1)

        address = add_entry(9, "IPv4 address / prefix", "192.168.1.177/24")
        gateway = add_entry(10, "Gateway", "192.168.1.1")
        dns = add_entry(11, "DNS servers (comma separated)", "1.1.1.1, 8.8.8.8")

        static_widgets = [
            grid.get_child_at(0, 9), address,
            grid.get_child_at(0, 10), gateway,
            grid.get_child_at(0, 11), dns,
        ]

        def update_network_fields(*_args):
            visible = network_mode.get_active_id() == "static"
            for widget in static_widgets:
                widget.set_visible(visible)

        network_mode.connect("changed", update_network_fields)
        update_network_fields()

        mode = "uefi" if Path("/sys/firmware/efi").is_dir() else "bios"
        mode_label = Gtk.Label(label=f"Boot mode: {mode.upper()} (detected automatically)")
        mode_label.set_xalign(0)
        grid.attach(mode_label, 0, 12, 2, 1)
        notice = Gtk.Label(label="The selected system disk will be erased. All other disks are excluded.")
        notice.set_xalign(0)
        notice.set_line_wrap(True)
        grid.attach(notice, 0, 13, 2, 1)

        dialog.show_all()
        update_network_fields()
        response = dialog.run()
        if response != Gtk.ResponseType.ACCEPT:
            dialog.destroy()
            return

        plain_password = password.get_text()
        repeated_password = password_confirm.get_text()
        try:
            validate_password(plain_password, repeated_password)
            hashed = subprocess.run(
                ["openssl", "passwd", "-6", "-stdin"],
                input=plain_password + "\n", text=True, encoding="utf-8", errors="replace",
                capture_output=True, check=True, timeout=10,
            ).stdout.strip()
            config = InstallConfig(
                hostname=hostname.get_text().strip(),
                username=username.get_text().strip(),
                timezone=timezone.get_text().strip(),
                user_password_hash=hashed,
                locale=locale.get_active_id() or "en_US.UTF-8",
                keyboard=keyboard.get_active_id() or "us",
                boot_mode=mode,
                network_interface=network_interface.get_active_id() or "",
                network_mode=network_mode.get_active_id() or "dhcp",
                network_address=address.get_text().strip(),
                network_gateway=gateway.get_text().strip(),
                network_dns=dns.get_text().strip(),
            )
            plan = build_plan(disk.path, config)
            request_disk_preflight(disk)
        except (ValueError, OSError, subprocess.SubprocessError, InstallPlanError, RuntimeError) as exc:
            dialog.destroy()
            error = Gtk.MessageDialog(
                transient_for=self, flags=Gtk.DialogFlags.MODAL, message_type=Gtk.MessageType.ERROR,
                buttons=Gtk.ButtonsType.CLOSE, text="Settings or disk preflight failed",
            )
            error.format_secondary_text(str(exc))
            error.run()
            error.destroy()
            return
        finally:
            plain_password = ""
            repeated_password = ""
            password.set_text("")
            password_confirm.set_text("")

        dialog.destroy()
        parts = "\n".join(
            f"{part.number}. {part.name}: {part.size_mib or 'remaining'} MiB, {part.filesystem}, {part.mountpoint or '—'}"
            for part in plan.partitions
        )
        confirm = Gtk.Dialog(
            title="Final destructive confirmation",
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL,
        )
        confirm.set_default_size(620, 420)
        confirm.set_border_width(20)
        confirm.add_button("Cancel", Gtk.ResponseType.CANCEL)
        confirm.add_button("ERASE DISK AND INSTALL", Gtk.ResponseType.ACCEPT)
        area = confirm.get_content_area()
        details = Gtk.Label(
            label=(
                f"Target disk: {plan.disk_path}\n"
                f"Boot mode: {plan.boot_mode.upper()}\n"
                f"Hostname: {config.hostname}\nAdministrator: {config.username}\n"
                f"Time zone: {config.timezone}\n\nPartition plan:\n{parts}\n\n"
                "All data on this disk will be permanently destroyed. Other disks are excluded."
            )
        )
        details.set_xalign(0)
        details.set_line_wrap(True)
        area.pack_start(details, True, True, 8)
        prompt = Gtk.Label(label=f"To authorize installation, type exactly: {disk.path}")
        prompt.set_xalign(0)
        area.pack_start(prompt, False, False, 8)
        typed_path = Gtk.Entry()
        typed_path.set_placeholder_text(disk.path)
        area.pack_start(typed_path, False, False, 8)
        confirm.show_all()
        response = confirm.run()
        typed = typed_path.get_text()
        confirm.destroy()
        if response != Gtk.ResponseType.ACCEPT:
            return
        if typed != disk.path:
            error = Gtk.MessageDialog(
                transient_for=self, flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.CLOSE,
                text="Confirmation does not match the selected disk",
            )
            error.run()
            error.destroy()
            return

        progress_dialog = Gtk.Dialog(
            title="Installing SMBKDV OS",
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL,
        )
        progress_dialog.set_default_size(620, 360)
        progress_dialog.set_border_width(16)
        progress_label = Gtk.Label(label="Подготовка установки...")
        progress_label.set_xalign(0)
        progress_dialog.get_content_area().pack_start(progress_label, False, False, 8)
        progress_bar = Gtk.ProgressBar()
        progress_bar.set_show_text(True)
        progress_bar.set_text("0%")
        progress_dialog.get_content_area().pack_start(progress_bar, False, False, 8)
        progress_view = Gtk.TextView()
        progress_view.set_editable(False)
        progress_view.set_cursor_visible(False)
        progress_scroll = Gtk.ScrolledWindow()
        progress_scroll.set_vexpand(True)
        progress_scroll.add(progress_view)
        progress_dialog.get_content_area().pack_start(progress_scroll, True, True, 8)
        progress_dialog.connect("delete-event", lambda *_args: True)
        buffer = progress_view.get_buffer()

        def append_progress(message, percent):
            end_iter = buffer.get_end_iter()
            buffer.insert(end_iter, f"{percent:3d}%  {message}\n")
            progress_label.set_text(message)
            last_percent["value"] = max(0, min(100, percent))
            progress_bar.set_fraction(last_percent["value"] / 100.0)
            progress_bar.set_text(f"{last_percent['value']}%")
            return False

        outcome = {"ok": False, "message": "Installer did not return a result."}
        last_percent = {"value": 0}

        def complete(ok, message):
            outcome["ok"] = ok
            outcome["message"] = message
            progress_label.set_text("Установка завершена." if ok else "Ошибка установки.")
            if ok:
                progress_bar.set_fraction(1.0)
                progress_bar.set_text("100%")
            progress_dialog.response(Gtk.ResponseType.OK)
            return False

        def worker():
            try:
                result = request_install(
                    disk, config, typed,
                    lambda percent, message: GLib.idle_add(append_progress, message, percent),
                )
                GLib.idle_add(complete, True, result.get("message", "Installation completed."))
            except Exception as exc:
                GLib.idle_add(append_progress, str(exc), last_percent["value"])
                GLib.idle_add(complete, False, str(exc))

        threading.Thread(target=worker, daemon=True).start()
        progress_dialog.show_all()
        progress_dialog.run()
        progress_dialog.destroy()

        result_dialog = Gtk.MessageDialog(
            transient_for=self, flags=Gtk.DialogFlags.MODAL,
            message_type=Gtk.MessageType.INFO if outcome["ok"] else Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.NONE,
            text="SMBKDV OS installation completed" if outcome["ok"] else "Installation failed",
        )
        if outcome["ok"]:
            result_dialog.format_secondary_text(
                outcome["message"] +
                "\n\nОтключите ISO-образ в настройках виртуальной машины или извлеките установочную флешку."
                "\nПосле этого нажмите «Перезагрузить», чтобы загрузиться с установленной системы."
            )
            result_dialog.add_button("Закрыть", Gtk.ResponseType.CLOSE)
            result_dialog.add_button("Перезагрузить", Gtk.ResponseType.ACCEPT)
            result_dialog.set_default_response(Gtk.ResponseType.ACCEPT)
        else:
            result_dialog.format_secondary_text(
                outcome["message"] + "\n\nУстановка остановлена. Проверьте ошибку перед повторной попыткой."
            )
            result_dialog.add_button("Закрыть", Gtk.ResponseType.CLOSE)

        response = result_dialog.run()
        result_dialog.destroy()
        if outcome["ok"] and response == Gtk.ResponseType.ACCEPT:
            try:
                subprocess.run(["systemctl", "reboot"], check=True, timeout=10)
            except (OSError, subprocess.SubprocessError) as exc:
                error = Gtk.MessageDialog(
                    transient_for=self, flags=Gtk.DialogFlags.MODAL,
                    message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.CLOSE,
                    text="Не удалось запустить перезагрузку",
                )
                error.format_secondary_text(str(exc))
                error.run()
                error.destroy()



def main() -> int:
    window = InstallerWindow()
    window.connect("destroy", Gtk.main_quit)
    window.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
