"""Shared output-only formatting; never changes roster identity or code keys."""
from copy import copy


def student_number_text(value):
    """Pad a validated number to at least two characters, retaining longer zeros."""
    text = str(value).strip() if value is not None else ''
    return text.zfill(2) if text else ''


def center_data_cell(cell):
    alignment = copy(cell.alignment)
    alignment.vertical = 'center'
    cell.alignment = alignment
