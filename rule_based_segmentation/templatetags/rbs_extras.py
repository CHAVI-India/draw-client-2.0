"""
Custom template filters for Rule-Based Segmentation templates.
"""
from django import template

from rule_based_segmentation.utils.pipeline_persistence import _rgb_dicom_to_hex

register = template.Library()


@register.filter
def color_hex(color_string):
    """Return a CSS ``#RRGGBB`` hex color for a stored ROI color.

    Accepts the canonical DICOM ``R\\G\\B`` form (or an already-hex value) and
    normalizes it to a 6-digit uppercase hex string suitable for inline CSS.
    Falls back to yellow (``#FFFF00``) for blank/invalid input.

    Usage::

        <span style="background-color: {{ rule.output_color|color_hex }}"></span>
    """
    return _rgb_dicom_to_hex(color_string)
