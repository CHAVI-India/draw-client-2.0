"""
Optional, per-node regex-based Patient ID normalization for outgoing C-STORE.

When a :class:`~dicom_server.models.RemoteDicomNode` has a
``patient_id_pattern`` / ``patient_id_replacement`` pair configured, every DICOM
instance C-STOREd to that node is sent with its PatientID ``(0010,0020)``
rewritten according to the rule. The rewrite is applied to the **in-memory**
dataset only — files on local disk are never modified, so local references and
re-exports keep the original Patient ID.

Semantics (a full-string Python ``re`` substitution)::

    re.fullmatch(pattern, original_patient_id).expand(replacement)

* The pattern must match the **entire** Patient ID (``re.fullmatch`` semantics);
  ``^``/``$`` anchors in the pattern are optional but harmless. A Patient ID the
  pattern does not fully explain is rejected (not sent) with a clear error —
  this guarantees that no un-normalized ID is ever C-STOREd to a node that has
  a rule configured.
* Capture groups in the pattern can be reused in the replacement with ``\\1``,
  ``\\2`` ... or ``\\g<name>``.
  Example: pattern ``MR/(\\d{2})/(\\d+)`` + replacement ``\\1_\\2`` turns
  ``MR/07/1234567`` into ``07_1234567``.
* If it is set, the rule is applied to *all* instances sent to the node (images
  and RTSTRUCT alike), regardless of which flow initiated the C-STORE.

This module is deliberately dependency-free (standard library ``re`` only) so it
can be imported from the model (validation) and the push service (application)
without circular imports.
"""

import re


class PatientIdTransformError(Exception):
    """Raised when a configured transform cannot be applied to a value."""


# Backreferences that may appear in a replacement string:
#   \1  \2  ...        (numeric group reference)
#   \g<1>  \g<name>    (explicit group reference)
_REPL_GROUP_RE = re.compile(r"\\(?:g<(\w+)>|(\d+))")


def validate_replacement(compiled_pattern, replacement):
    """
    Validate a replacement template against a compiled pattern.

    Returns an error message string if ``replacement`` references a capture
    group that does not exist in ``compiled_pattern``, otherwise ``None``.
    This catches the most common misconfiguration (referencing a non-existent
    group) at save time. Bad escapes (e.g. ``\\q``) are still caught at
    runtime by :meth:`PatientIdTransform.transform`.
    """
    group_index = compiled_pattern.groupindex or {}
    num_groups = compiled_pattern.groups

    for match in _REPL_GROUP_RE.finditer(replacement):
        named = match.group(1)
        numbered = match.group(2)
        if named is not None:
            if named not in group_index:
                return (f"Replacement references unknown named group "
                        f"'{named}' (the pattern has no such group).")
        elif numbered is not None:
            try:
                idx = int(numbered)
            except ValueError:
                return f"Invalid group reference '\\{numbered}' in the replacement."
            if idx == 0:
                return "Replacement references group \\0, which is not allowed."
            if idx > num_groups:
                return (f"Replacement references group \\{idx}, but the pattern "
                        f"has only {num_groups} capture group(s).")
    return None


class PatientIdTransform:
    """A compiled (pattern, replacement) rule for rewriting Patient IDs."""

    def __init__(self, pattern, replacement):
        if not pattern:
            raise ValueError("pattern must be a non-empty string")
        self._compiled = re.compile(pattern)
        self._replacement = replacement
        self.pattern = pattern
        self.replacement = replacement

    def transform(self, patient_id):
        """
        Rewrite ``patient_id`` and return the new value.

        Raises :class:`PatientIdTransformError` when the pattern does not fully
        match (so the caller can refuse to send an un-normalized ID) or when
        the replacement template is malformed (e.g. references a group that did
        not participate in the match).
        """
        if patient_id is None:
            patient_id = ''
        match = self._compiled.fullmatch(patient_id)
        if match is None:
            raise PatientIdTransformError(
                f"Patient ID '{patient_id}' does not fully match the configured "
                f"pattern '{self.pattern}'; refusing to send an un-normalized ID."
            )
        try:
            new_id = match.expand(self._replacement)
        except (re.error, IndexError, ValueError) as exc:
            # re.error: bad escape / invalid numeric group reference
            # IndexError: unknown named group in \g<name>
            raise PatientIdTransformError(
                f"Patient ID replacement template is malformed: {exc}"
            )
        if not new_id:
            raise PatientIdTransformError(
                f"The replacement rewrites Patient ID '{patient_id}' to an empty "
                f"value; refusing to send an instance without a Patient ID."
            )
        if len(new_id) > 64:
            raise PatientIdTransformError(
                f"The replacement rewrites Patient ID '{patient_id}' to a value of "
                f"{len(new_id)} characters; PatientID is an SH value (max 64)."
            )
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in new_id):
            raise PatientIdTransformError(
                f"The replacement rewrites Patient ID '{patient_id}' to a value "
                f"containing control characters."
            )
        return new_id

    def apply_to_dataset(self, ds):
        """
        Rewrite ``ds.PatientID`` in place (in-memory only).

        Returns a ``(original, transformed)`` tuple. Raises
        :class:`PatientIdTransformError` on no-match / malformed replacement.
        """
        original = getattr(ds, 'PatientID', None) or ''
        new_id = self.transform(original)
        ds.PatientID = new_id
        return original, new_id
