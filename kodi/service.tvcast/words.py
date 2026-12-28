"""Texts of the add-on, in the language chosen in Kodi. They live in resources/language."""
import xbmcaddon

ADDON = xbmcaddon.Addon()


def tr(i):
    return ADDON.getLocalizedString(i)
