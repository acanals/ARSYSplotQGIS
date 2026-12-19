# -*- coding: utf-8 -*-
"""ARSYSplotQGIS plugin entry (Vector menu + toolbar + Help)."""
from contextlib import suppress
import os

from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction

from .dock import ARSYSDock
from .i18n_ui import load as load_ui_strings
from .i18n_ui import t

PLUGIN_DIR = os.path.dirname(__file__)
ICONS_DIR = os.path.join(PLUGIN_DIR, 'icons')
MENU_NAME = 'ARSYSplotQGIS'


class ARSYSplotQGISPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.help_action = None
        self.dock = None

    def initGui(self):
        with suppress(Exception):
            load_ui_strings('en')
        icon = QIcon(os.path.join(ICONS_DIR, 'ArcheIcon.png'))
        tip = t('plugin.toolbar_tip')
        self.action = QAction(icon, t('title.plugin'), self.iface.mainWindow())
        self.action.setToolTip(tip)
        self.action.setStatusTip(tip)
        self.action.setWhatsThis(t('plugin.whats_this'))
        self.action.triggered.connect(self.run)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToMenu(MENU_NAME, self.action)
        self.iface.addPluginToVectorMenu(MENU_NAME, self.action)
        self.help_action = QAction(icon, t('title.plugin'), self.iface.mainWindow())
        self.help_action.setToolTip(tip)
        self.help_action.setStatusTip(tip)
        self.help_action.triggered.connect(self.show_help)
        try:
            self.iface.pluginHelpMenu().addAction(self.help_action)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            self.help_action = None

    def unload(self):
        if self.help_action is not None:
            with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                self.iface.pluginHelpMenu().removeAction(self.help_action)
            self.help_action = None
        if self.action:
            self.iface.removeToolBarIcon(self.action)
            self.iface.removePluginMenu(MENU_NAME, self.action)
            self.iface.removePluginVectorMenu(MENU_NAME, self.action)
        if self.dock:
            self.dock._force_close = True
            self.dock.close()
            self.dock.deleteLater()
            self.dock = None

    def show_help(self):
        # In-app modal (Lite-style). Fallbacks: system browser, then showPluginHelp.
        parent = None
        with suppress(AttributeError, RuntimeError, TypeError, ValueError):
            parent = self.dock if self.dock is not None else self.iface.mainWindow()
        try:
            from .help_dialog import show_help_dialog
            if show_help_dialog(parent):
                return
        except (ImportError, AttributeError, RuntimeError, TypeError, ValueError, OSError):
            pass
        help_path = os.path.realpath(os.path.join(PLUGIN_DIR, 'index.html'))
        if os.path.isfile(help_path):
            from qgis.PyQt.QtCore import QUrl
            from qgis.PyQt.QtGui import QDesktopServices
            if QDesktopServices.openUrl(QUrl.fromLocalFile(help_path)):
                return
        with suppress(ImportError, AttributeError, RuntimeError, TypeError, ValueError):
            from qgis.utils import showPluginHelp
            showPluginHelp(packageName='ARSYSplotQGIS', filename='index')

    def run(self):
        if self.dock is None:
            self.dock = ARSYSDock(self.iface)
        self.dock.show()
        self.dock.raise_()
        self.dock.activateWindow()
