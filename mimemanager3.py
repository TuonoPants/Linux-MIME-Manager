#!/usr/bin/env python3
"""MIME Manager: manage file types and application associations (GTK 3)."""
import os, re, shutil, subprocess, sys
from xml.sax.saxutils import escape, quoteattr
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gio, GLib, GdkPixbuf

DATA = GLib.get_user_data_dir()
MIMEAPPS = os.path.join(GLib.get_user_config_dir(), "mimeapps.list")
PACKAGES = os.path.join(DATA, "mime", "packages")


def read_globs():
    globs = {}
    for base in [DATA] + list(GLib.get_system_data_dirs()):
        try:
            with open(os.path.join(base, "mime", "globs2"), encoding="utf-8") as f:
                for line in f:
                    parts = line.strip().split(":")
                    if not line.startswith("#") and len(parts) >= 3:
                        globs.setdefault(parts[1], set()).add(parts[2])
        except OSError:
            pass
    return globs


def all_apps():
    return sorted((a for a in Gio.AppInfo.get_all() if a.get_id()),
                  key=lambda a: a.get_display_name().lower())


def custom_file(mime):
    return os.path.join(PACKAGES, "mimemgr-" + mime.replace("/", "-") + ".xml")


def tree(store, titles):
    view = Gtk.TreeView(model=store)
    for col, title in titles:
        c = Gtk.TreeViewColumn(title, Gtk.CellRendererText(ellipsize=3), text=col)
        c.set_resizable(True)
        c.set_expand(True)
        c.set_min_width(110)
        c.set_sort_column_id(col)
        view.append_column(c)
    scroll = Gtk.ScrolledWindow()
    scroll.add(view)
    return view, scroll


def button(box, label, callback):
    b = Gtk.Button(label=label)
    b.connect("clicked", lambda *_: callback())
    box.pack_start(b, False, False, 0)


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="MIME Manager")
        self.set_default_size(1100, 680)
        header = Gtk.HeaderBar(show_close_button=True, title="MIME Manager")
        self.set_titlebar(header)
        for label, cb in [("Identify file", self.identify), ("New type", self.new_type),
                          ("Back up", self.backup), ("Restore", self.restore),
                          ("Refresh", self.reload)]:
            b = Gtk.Button(label=label)
            b.connect("clicked", lambda _, f=cb: f())
            header.pack_start(b)

        stack = Gtk.Stack()
        header.pack_end(Gtk.StackSwitcher(stack=stack))
        self.add(stack)

        # ---- File types page ----
        paned = Gtk.Paned(position=660)
        stack.add_titled(paned, "types", "File types")
        left = Gtk.Box(orientation=1, spacing=6, border_width=8)
        bar = Gtk.Box(spacing=6)
        self.search = Gtk.SearchEntry(placeholder_text="Search type, description, extension or app")
        self.category = Gtk.ComboBoxText()
        bar.pack_start(self.search, True, True, 0)
        bar.pack_start(self.category, False, False, 0)
        left.pack_start(bar, False, False, 0)
        self.types = Gtk.ListStore(str, str, str, str)
        self.filter = self.types.filter_new()
        self.filter.set_visible_func(self.visible)
        self.view, scroll = tree(Gtk.TreeModelSort(model=self.filter),
                                 [(0, "MIME type"), (1, "Description"),
                                  (2, "Extensions"), (3, "Default app")])
        left.pack_start(scroll, True, True, 0)
        paned.pack1(left, True, False)

        right = Gtk.Box(orientation=1, spacing=6, border_width=8)
        self.info = Gtk.Label(xalign=0, wrap=True, selectable=True)
        right.pack_start(self.info, False, False, 0)
        row = Gtk.Box(spacing=6)
        self.icon = Gtk.Image(pixel_size=48)
        row.pack_start(self.icon, False, False, 0)
        button(row, "Set icon", self.set_icon)
        button(row, "Reset icon", self.reset_icon)
        right.pack_start(row, False, False, 0)
        self.handlers = Gtk.ListStore(str, str, str)  # name, status, id
        self.hview, scroll = tree(self.handlers, [(0, "Application"), (1, "Status")])
        right.pack_start(scroll, True, True, 0)
        row = Gtk.Box(spacing=6)
        button(row, "Set default", self.set_default)
        button(row, "Remove", self.remove_assoc)
        button(row, "Reset type", self.reset_type)
        button(row, "Delete custom type", self.delete_type)
        right.pack_start(row, False, False, 0)
        row = Gtk.Box(spacing=6)
        button(row, "Add extension to this type", self.add_extension)
        right.pack_start(row, False, False, 0)
        row = Gtk.Box(spacing=6)
        self.any_app = Gtk.ComboBoxText()
        row.pack_start(self.any_app, True, True, 0)
        button(row, "Add application", self.add_assoc)
        right.pack_start(row, False, False, 0)
        paned.pack2(right, False, False)

        # ---- Applications page ----
        apane = Gtk.Paned(position=350)
        stack.add_titled(apane, "apps", "Applications")
        self.apps = Gtk.ListStore(str, str)
        self.aview, scroll = tree(self.apps, [(0, "Application")])
        apane.pack1(scroll, True, False)
        box = Gtk.Box(orientation=1, spacing=6, border_width=8)
        self.supported = Gtk.ListStore(str, str, str)
        self.sview, scroll = tree(self.supported, [(0, "Supported type"), (1, "Description"),
                                                   (2, "Current default")])
        self.sview.get_selection().set_mode(Gtk.SelectionMode.MULTIPLE)
        box.pack_start(scroll, True, True, 0)
        row = Gtk.Box(spacing=6)
        button(row, "Select all", lambda: self.sview.get_selection().select_all())
        button(row, "Make default for selected", self.bulk_default)
        box.pack_start(row, False, False, 0)
        apane.pack2(box, True, False)

        self.search.connect("search-changed", lambda *_: self.filter.refilter())
        self.category.connect("changed", lambda *_: self.filter.refilter())
        self.view.get_selection().connect("changed", lambda *_: self.show_type())
        self.aview.get_selection().connect("changed", lambda *_: self.show_app())
        self.reload()

    # ---- data ----
    def reload(self):
        mime, app_id = self.selected(self.view, 0), self.selected(self.aview, 1)
        self.globs = read_globs()
        self.applist = all_apps()
        names = set(Gio.content_types_get_registered())
        for a in self.applist:
            names.update(a.get_supported_types() or [])  # includes URL schemes
        self.types.clear()
        for t in sorted(names):
            self.types.append([t, Gio.content_type_get_description(t),
                               " ".join(sorted(self.globs.get(t, []))), self.default_name(t)])
        current = self.category.get_active_text()
        cats = ["All categories"] + sorted({t.split("/")[0] for t in names})
        self.category.remove_all()
        for c in cats:
            self.category.append_text(c)
        self.category.set_active(cats.index(current) if current in cats else 0)
        self.any_app.remove_all()
        self.apps.clear()
        for a in self.applist:
            self.any_app.append(a.get_id(), a.get_display_name())
            self.apps.append([a.get_display_name(), a.get_id()])
        if mime:
            self.select_type(mime)
        for r in self.apps:
            if r[1] == app_id:
                self.aview.get_selection().select_iter(r.iter)

    def default_name(self, mime):
        app = Gio.AppInfo.get_default_for_type(mime, False)
        return app.get_display_name() if app else ""

    def visible(self, model, it, _):
        row = [model[it][i] or "" for i in range(4)]
        cat = self.category.get_active_text()
        if cat and cat != "All categories" and not row[0].startswith(cat + "/"):
            return False
        return self.search.get_text().lower() in " ".join(row).lower()

    def selected(self, view, col):
        model, it = view.get_selection().get_selected()
        return model[it][col] if it else None

    def find_app(self, app_id):
        return next((a for a in self.applist if a.get_id() == app_id), None)

    def select_type(self, mime):
        self.search.set_text("")
        self.category.set_active(0)
        self.filter.refilter()
        for r in self.view.get_model():
            if r[0] == mime:
                self.view.get_selection().select_iter(r.iter)
                self.view.scroll_to_cell(r.path, None, True, 0.4, 0)
                return

    def show_type(self):
        mime = self.selected(self.view, 0)
        self.handlers.clear()
        self.icon.clear()
        if mime:
            self.icon.set_from_gicon(Gio.content_type_get_icon(mime), Gtk.IconSize.DIALOG)
        if not mime:
            self.info.set_text("Select a file type.")
            return
        self.info.set_text("%s\n%s\nExtensions: %s" % (
            mime, Gio.content_type_get_description(mime),
            " ".join(sorted(self.globs.get(mime, []))) or "none"))
        if not self.globs.get(mime) and not mime.startswith(("x-scheme-handler/", "inode/")):
            self.info.set_text(self.info.get_text() + "\n\nWarning: no extension is linked "
                               "to this type, so files may not be detected as it.")
        default = Gio.AppInfo.get_default_for_type(mime, False)
        default_id = default.get_id() if default else None
        recommended = {a.get_id() for a in Gio.AppInfo.get_recommended_for_type(mime)}
        apps = Gio.AppInfo.get_all_for_type(mime)
        if default and default_id not in {a.get_id() for a in apps}:
            apps.insert(0, default)
        for a in apps:
            if a.get_id():
                status = ("Default" if a.get_id() == default_id else
                          "Recommended" if a.get_id() in recommended else "Compatible")
                self.handlers.append([a.get_display_name(), status, a.get_id()])

    def show_app(self):
        app = self.find_app(self.selected(self.aview, 1))
        self.supported.clear()
        for t in sorted(set(app.get_supported_types() or [])) if app else []:
            self.supported.append([t, Gio.content_type_get_description(t), self.default_name(t)])

    # ---- actions ----
    def message(self, text, question=False):
        d = Gtk.MessageDialog(transient_for=self, modal=True, text=text,
                              buttons=Gtk.ButtonsType.OK_CANCEL if question else Gtk.ButtonsType.OK)
        ok = d.run() == Gtk.ResponseType.OK
        d.destroy()
        return ok

    def apply(self, action):
        try:
            action()
        except (GLib.Error, OSError, subprocess.CalledProcessError) as e:
            self.message("Operation failed: %s" % e)
        self.reload()

    def with_handler(self, method):
        mime, app = self.selected(self.view, 0), self.find_app(self.selected(self.hview, 2))
        if mime and app:
            self.apply(lambda: getattr(app, method)(mime))

    def set_default(self):
        self.with_handler("set_as_default_for_type")

    def remove_assoc(self):
        self.with_handler("remove_supports_type")

    def add_assoc(self):
        mime, app = self.selected(self.view, 0), self.find_app(self.any_app.get_active_id())
        if mime and app:
            self.apply(lambda: app.add_supports_type(mime))

    def reset_type(self):
        mime = self.selected(self.view, 0)
        if mime and self.message("Reset your associations for %s?" % mime, True):
            self.apply(lambda: Gio.AppInfo.reset_type_associations(mime))

    def bulk_default(self):
        app = self.find_app(self.selected(self.aview, 1))
        model, paths = self.sview.get_selection().get_selected_rows()
        mimes = [model[p][0] for p in paths]
        if app and mimes and self.message("Make %s the default for %d type(s)?" %
                                          (app.get_display_name(), len(mimes)), True):
            self.apply(lambda: [app.set_as_default_for_type(m) for m in mimes])

    def choose(self, title, save=False):
        d = Gtk.FileChooserDialog(title=title, transient_for=self,
                                  action=Gtk.FileChooserAction.SAVE if save
                                  else Gtk.FileChooserAction.OPEN)
        d.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "OK", Gtk.ResponseType.OK)
        if save:
            d.set_current_name("mimeapps-backup.list")
            d.set_do_overwrite_confirmation(True)
        path = d.get_filename() if d.run() == Gtk.ResponseType.OK else None
        d.destroy()
        return path

    def identify(self):
        path = self.choose("Identify a file")
        if not path:
            return
        try:
            info = Gio.File.new_for_path(path).query_info("standard::content-type", 0, None)
        except GLib.Error as e:
            self.message("Could not read the file: %s" % e)
            return
        mime = info.get_content_type()
        self.select_type(mime)
        self.message("%s\n\nDetected as: %s\nOpens with: %s\n\n"
                     "If the type is wrong, select the correct type in the list and click "
                     "\u201cAdd extension to this type\u201d." %
                     (os.path.basename(path), mime, self.default_name(mime) or "nothing"))

    def add_extension(self):
        mime = self.selected(self.view, 0)
        if not mime or mime.startswith(("x-scheme-handler/", "inode/")):
            self.message("Select a file type first.")
            return
        d = Gtk.Dialog(title="Add extension", transient_for=self, modal=True)
        d.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Add", Gtk.ResponseType.OK)
        entry = Gtk.Entry(placeholder_text="Extension, e.g. FCStd", margin=8, width_chars=30)
        d.get_content_area().add(entry)
        d.show_all()
        ok = d.run() == Gtk.ResponseType.OK
        ext = entry.get_text().strip().lstrip("*.")
        d.destroy()
        if not ok:
            return
        if not re.fullmatch(r"[A-Za-z0-9._+-]+", ext):
            self.message("Enter a valid extension.")
            return
        # A type with no definition yet also needs a description.
        extra = ""
        if mime not in Gio.content_types_get_registered():
            extra = "    <comment>%s file</comment>\n" % escape(ext)
        def go():
            os.makedirs(PACKAGES, exist_ok=True)
            name = custom_file(mime)[:-4] + "-ext-" + ext.lower() + ".xml"
            with open(name, "w", encoding="utf-8") as f:
                f.write('<?xml version="1.0" encoding="UTF-8"?>\n'
                        '<mime-info xmlns="http://www.freedesktop.org/standards/shared-mime-info">\n'
                        '  <mime-type type=%s>\n%s    <glob pattern=%s weight="80"/>\n'
                        '  </mime-type>\n</mime-info>\n' %
                        (quoteattr(mime), extra, quoteattr("*." + ext)))
            self.update_database()
        self.apply(go)
        GLib.timeout_add(3000, lambda: self.reload())
        self.message("Added *.%s to %s. Check that the default app is right, then close "
                     "all file manager windows (or run: nemo -q) and try again." % (ext, mime))

    def icon_paths(self, mime):
        name = "mimemgr-" + mime.replace("/", "-")
        sizes = (16, 22, 24, 32, 48, 64, 96, 128, 256)
        pngs = {n: os.path.join(DATA, "icons", "hicolor", "%dx%d" % (n, n),
                                "mimetypes", name + ".png") for n in sizes}
        return name, pngs, custom_file(mime)[:-4] + "-icon.xml"

    def refresh_icons(self):
        theme = os.path.join(DATA, "icons", "hicolor")
        os.utime(theme)
        if os.path.exists(os.path.join(theme, "icon-theme.cache")):
            subprocess.run(["gtk-update-icon-cache", "-f", "-t", theme], check=True)
        self.update_database()
        Gtk.IconTheme.get_default().rescan_if_needed()
        GLib.timeout_add(3000, lambda: self.reload())

    def set_icon(self):
        mime = self.selected(self.view, 0)
        if not mime or mime.startswith("x-scheme-handler/"):
            self.message("Select a file type first.")
            return
        path = self.choose("Choose an icon (square PNG or SVG works best)")
        if not path:
            return
        name, pngs, xml = self.icon_paths(mime)
        extra = ""
        if mime not in Gio.content_types_get_registered():
            extra = "    <comment>%s</comment>\n" % escape(mime)
        def go():
            images = {n: GdkPixbuf.Pixbuf.new_from_file_at_size(path, n, n) for n in pngs}
            for n, target in pngs.items():
                os.makedirs(os.path.dirname(target), exist_ok=True)
                images[n].savev(target, "png", [], [])
            os.makedirs(PACKAGES, exist_ok=True)
            # Setting both names stops the theme's generic icon taking priority.
            with open(xml, "w", encoding="utf-8") as f:
                f.write('<?xml version="1.0" encoding="UTF-8"?>\n'
                        '<mime-info xmlns="http://www.freedesktop.org/standards/shared-mime-info">\n'
                        '  <mime-type type=%s>\n%s    <icon name=%s/>\n    <generic-icon name=%s/>\n'
                        '  </mime-type>\n</mime-info>\n' %
                        (quoteattr(mime), extra, quoteattr(name), quoteattr(name)))
            self.refresh_icons()
        self.apply(go)

    def reset_icon(self):
        mime = self.selected(self.view, 0)
        if not mime:
            return
        _, pngs, xml = self.icon_paths(mime)
        if not os.path.exists(xml):
            self.message("No custom icon has been set for this type.")
            return
        def go():
            for target in list(pngs.values()) + [xml]:
                if os.path.exists(target):
                    os.remove(target)
            self.refresh_icons()
        self.apply(go)

    def backup(self):
        if not os.path.exists(MIMEAPPS):
            self.message("You have no custom associations to back up yet.")
            return
        path = self.choose("Back up associations", save=True)
        if path:
            self.apply(lambda: shutil.copyfile(MIMEAPPS, path))

    def restore(self):
        path = self.choose("Restore associations")
        if not path or not self.message("Replace your current associations?", True):
            return
        def go():
            kf = GLib.KeyFile()
            kf.load_from_file(path, GLib.KeyFileFlags.NONE)  # rejects invalid files
            if os.path.exists(MIMEAPPS):
                shutil.copyfile(MIMEAPPS, MIMEAPPS + ".bak")
            shutil.copyfile(path, MIMEAPPS)
        self.apply(go)
        GLib.timeout_add(1000, lambda: self.reload())

    def update_database(self):
        subprocess.run(["update-mime-database", os.path.join(DATA, "mime")], check=True)

    def new_type(self):
        d = Gtk.Dialog(title="New file type", transient_for=self, modal=True)
        d.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Create", Gtk.ResponseType.OK)
        entries = []
        for hint in ["MIME type, e.g. application/x-myformat", "Description",
                     "Pattern, e.g. *.myf"]:
            e = Gtk.Entry(placeholder_text=hint, width_chars=40, margin=4)
            d.get_content_area().add(e)
            entries.append(e)
        d.show_all()
        ok = d.run() == Gtk.ResponseType.OK
        mime, desc, glob = [e.get_text().strip() for e in entries]
        d.destroy()
        if not ok:
            return
        if not re.fullmatch(r"[a-z0-9.+-]+/[a-z0-9.+_-]+", mime) or not desc or not glob:
            self.message("Enter a valid lowercase type, a description and a pattern.")
            return
        if Gio.content_type_get_description(mime) and mime in Gio.content_types_get_registered():
            self.message("That type already exists.")
            return
        def go():
            os.makedirs(PACKAGES, exist_ok=True)
            with open(custom_file(mime), "w", encoding="utf-8") as f:
                f.write('<?xml version="1.0" encoding="UTF-8"?>\n'
                        '<mime-info xmlns="http://www.freedesktop.org/standards/shared-mime-info">\n'
                        '  <mime-type type=%s>\n    <comment>%s</comment>\n    <glob pattern=%s/>\n'
                        '  </mime-type>\n</mime-info>\n' % (quoteattr(mime), escape(desc), quoteattr(glob)))
            self.update_database()
        self.apply(go)

    def delete_type(self):
        mime = self.selected(self.view, 0)
        if not mime or not os.path.exists(custom_file(mime)):
            self.message("Only types created in MIME Manager can be deleted.")
        elif self.message("Delete %s?" % mime, True):
            def go():
                Gio.AppInfo.reset_type_associations(mime)
                os.remove(custom_file(mime))
                self.update_database()
            self.apply(go)


def install():
    target = os.path.expanduser("~/.local/bin/mimemanager.py")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    os.makedirs(os.path.join(DATA, "applications"), exist_ok=True)
    if os.path.abspath(__file__) != target:
        shutil.copyfile(__file__, target)
    os.chmod(target, 0o755)
    with open(os.path.join(DATA, "applications", "mimemanager.desktop"), "w") as f:
        f.write("[Desktop Entry]\nType=Application\nName=MIME Manager\n"
                "Comment=Manage file types and associations\nExec=\"%s\"\n"
                "Icon=preferences-desktop-default-applications\n"
                "Categories=Settings;GTK;\n" % target)
    print("Installed. Find 'MIME Manager' in the menu.")


def activate(app):
    win = app.get_active_window() or Window(app)
    win.show_all()
    win.present()


if __name__ == "__main__":
    if "--install" in sys.argv:
        install()
    else:
        application = Gtk.Application(application_id="local.mimemanager")
        application.connect("activate", activate)
        sys.exit(application.run(sys.argv))