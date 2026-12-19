"""
Tests for the optional per-node regex-based Patient ID normalization that is
applied to every instance C-STOREd to a remote node (in memory only; local
files are never rewritten).

Covers:
  * PatientIdTransform unit semantics (full-match, replacement groups, and the
    strict failure modes that guarantee no un-normalized ID is ever sent)
  * _build_patient_id_transform (build-time configuration checks)
  * RemoteDicomNode.clean() validation (pairing + regex validity)
  * RemoteDicomNodeForm validation
  * End-to-end: a local pynetdicom SCP captures the PatientID actually sent
    over the wire by send_dicom_files_to_node, for CT images and RTSTRUCT.
"""

import os
import tempfile
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from pynetdicom import AE, evt
from pydicom import Dataset, FileDataset, FileMetaDataset, dcmread
from pynetdicom.sop_class import CTImageStorage, RTStructureSetStorage
from pydicom.uid import ExplicitVRLittleEndian

from dicom_server.cstore_push_service import (
    _build_patient_id_transform,
    send_dicom_files_to_node,
)
from dicom_server.forms import RemoteDicomNodeForm as LegacyNodeForm
from dicom_server.forms_qr import RemoteDicomNodeForm as QrNodeForm
from dicom_server.models import DicomServerConfig, RemoteDicomNode
from dicom_server.patient_id_transform import (
    PatientIdTransform,
    PatientIdTransformError,
    validate_replacement,
)

HOSPITAL_PATTERN = r'MR/(\d{2})/(\d+)'
HOSPITAL_REPLACEMENT = r'\1_\2'


# ---------------------------------------------------------------------------
# Unit: PatientIdTransform
# ---------------------------------------------------------------------------

class PatientIdTransformTests(SimpleTestCase):
    """Pure transform semantics (no database)."""

    def test_basic_rewrite(self):
        t = PatientIdTransform(HOSPITAL_PATTERN, HOSPITAL_REPLACEMENT)
        self.assertEqual(t.transform('MR/07/1234567'), '07_1234567')

    def test_anchored_pattern(self):
        t = PatientIdTransform(r'^MR/(\d{2})/(\d+)$', r'\1_\2')
        self.assertEqual(t.transform('MR/07/1234567'), '07_1234567')

    def test_trimmed_source_id(self):
        # fullmatch is applied to the value as-is; surrounding whitespace
        # makes the ID not fully match unless the pattern allows it.
        t = PatientIdTransform(r'\s*MR/(\d{2})/(\d+)\s*', r'\1_\2')
        self.assertEqual(t.transform('  MR/07/1234567  '), '07_1234567')

    def test_no_full_match_raises(self):
        t = PatientIdTransform(HOSPITAL_PATTERN, HOSPITAL_REPLACEMENT)
        with self.assertRaises(PatientIdTransformError) as ctx:
            t.transform('PLAIN123')
        self.assertIn('does not fully match', str(ctx.exception))

    def test_partial_string_raises(self):
        # trailing garbage must not be silently dropped/kept
        t = PatientIdTransform(HOSPITAL_PATTERN, HOSPITAL_REPLACEMENT)
        with self.assertRaises(PatientIdTransformError):
            t.transform('MR/07/1234567EXTRA')

    def test_empty_id_raises(self):
        t = PatientIdTransform(HOSPITAL_PATTERN, HOSPITAL_REPLACEMENT)
        with self.assertRaises(PatientIdTransformError):
            t.transform('')

    def test_none_id_raises(self):
        t = PatientIdTransform(HOSPITAL_PATTERN, HOSPITAL_REPLACEMENT)
        with self.assertRaises(PatientIdTransformError):
            t.transform(None)

    def test_unknown_numeric_group_raises(self):
        t = PatientIdTransform(HOSPITAL_PATTERN, r'\1_\3')
        with self.assertRaises(PatientIdTransformError) as ctx:
            t.transform('MR/07/1234567')
        self.assertIn('malformed', str(ctx.exception))

    def test_unknown_named_group_raises(self):
        t = PatientIdTransform(r'MR/(?P<dept>\d{2})/(?P<serial>\d+)', r'\g<nope>')
        with self.assertRaises(PatientIdTransformError):
            t.transform('MR/07/1234567')

    def test_named_groups(self):
        t = PatientIdTransform(r'MR/(?P<dept>\d{2})/(?P<serial>\d+)',
                               r'\g<serial>-\g<dept>')
        self.assertEqual(t.transform('MR/07/1234567'), '1234567-07')

    def test_empty_result_raises(self):
        t = PatientIdTransform('.*', '')
        with self.assertRaises(PatientIdTransformError) as ctx:
            t.transform('abc')
        self.assertIn('empty', str(ctx.exception))

    def test_overlong_result_raises(self):
        t = PatientIdTransform('a+', 'a' * 70)
        with self.assertRaises(PatientIdTransformError) as ctx:
            t.transform('aaa')
        self.assertIn('64', str(ctx.exception))

    def test_control_char_result_raises(self):
        t = PatientIdTransform('a+', 'a\nb')
        with self.assertRaises(PatientIdTransformError) as ctx:
            t.transform('aaa')
        self.assertIn('control characters', str(ctx.exception))

    def test_apply_to_dataset_rewrites_in_memory(self):
        ds = Dataset()
        ds.PatientID = 'MR/07/1234567'
        t = PatientIdTransform(HOSPITAL_PATTERN, HOSPITAL_REPLACEMENT)
        original, new = t.apply_to_dataset(ds)
        self.assertEqual((original, new), ('MR/07/1234567', '07_1234567'))
        self.assertEqual(ds.PatientID, '07_1234567')

    def test_empty_pattern_rejected(self):
        with self.assertRaises(ValueError):
            PatientIdTransform('', 'x')


class ValidateReplacementTests(SimpleTestCase):
    def test_valid_replacement_ok(self):
        import re
        self.assertIsNone(validate_replacement(re.compile(HOSPITAL_PATTERN),
                                               HOSPITAL_REPLACEMENT))

    def test_unknown_numeric_group(self):
        import re
        err = validate_replacement(re.compile(HOSPITAL_PATTERN), r'\1_\3')
        self.assertIn('group', err)

    def test_unknown_named_group(self):
        import re
        err = validate_replacement(re.compile(r'MR/(?P<a>\d)'), r'\g<nope>')
        self.assertIn('named group', err)

    def test_plain_replacement_ok(self):
        import re
        self.assertIsNone(validate_replacement(re.compile(HOSPITAL_PATTERN),
                                               'VAR/'))


# ---------------------------------------------------------------------------
# Unit: _build_patient_id_transform
# ---------------------------------------------------------------------------

def _node(pattern='', replacement=''):
    return SimpleNamespace(name='TEST_NODE',
                           patient_id_pattern=pattern,
                           patient_id_replacement=replacement)


class BuildPatientIdTransformTests(SimpleTestCase):
    def test_none_when_unset(self):
        self.assertIsNone(_build_patient_id_transform(_node()))

    def test_none_when_blank(self):
        self.assertIsNone(_build_patient_id_transform(_node('  ', ' ')))

    def test_builds_when_set(self):
        t = _build_patient_id_transform(_node(HOSPITAL_PATTERN, HOSPITAL_REPLACEMENT))
        self.assertIsInstance(t, PatientIdTransform)
        self.assertEqual(t.transform('MR/07/1234567'), '07_1234567')

    def test_replacement_without_pattern_raises(self):
        with self.assertRaises(ValueError) as ctx:
            _build_patient_id_transform(_node('', '\\1'))
        self.assertIn('no pattern', str(ctx.exception))

    def test_invalid_pattern_raises(self):
        with self.assertRaises(ValueError) as ctx:
            _build_patient_id_transform(_node('MR/(', r'\1'))
        self.assertIn('invalid Patient ID pattern', str(ctx.exception))


# ---------------------------------------------------------------------------
# Model validation
# ---------------------------------------------------------------------------

class RemoteDicomNodePatientIdCleanTests(TestCase):
    """RemoteDicomNode.clean() must enforce pairing and regex validity."""

    def _node(self, **kwargs):
        defaults = {'name': 'Node', 'host': '127.0.0.1', 'port': 11112,
                    'incoming_ae_title': 'TARGET_AE'}
        defaults.update(kwargs)
        return RemoteDicomNode(**defaults)

    def test_both_set_is_valid(self):
        node = self._node(patient_id_pattern=HOSPITAL_PATTERN,
                          patient_id_replacement=HOSPITAL_REPLACEMENT)
        node.full_clean()

    def test_both_empty_is_valid(self):
        self._node().full_clean()

    def test_pattern_without_replacement_invalid(self):
        node = self._node(patient_id_pattern=HOSPITAL_PATTERN)
        with self.assertRaises(ValidationError) as ctx:
            node.full_clean()
        self.assertIn('patient_id_replacement', ctx.exception.message_dict)

    def test_replacement_without_pattern_invalid(self):
        node = self._node(patient_id_replacement=HOSPITAL_REPLACEMENT)
        with self.assertRaises(ValidationError) as ctx:
            node.full_clean()
        self.assertIn('patient_id_pattern', ctx.exception.message_dict)

    def test_invalid_regex_invalid(self):
        node = self._node(patient_id_pattern='MR/(',
                          patient_id_replacement='x')
        with self.assertRaises(ValidationError) as ctx:
            node.full_clean()
        self.assertIn('patient_id_pattern', ctx.exception.message_dict)

    def test_replacement_with_unknown_group_invalid(self):
        node = self._node(patient_id_pattern=HOSPITAL_PATTERN,
                          patient_id_replacement=r'\1_\3')
        with self.assertRaises(ValidationError) as ctx:
            node.full_clean()
        self.assertIn('patient_id_replacement', ctx.exception.message_dict)


# ---------------------------------------------------------------------------
# Form validation
# ---------------------------------------------------------------------------

class RemoteDicomNodeFormPatientIdTests(TestCase):
    """
    Both RemoteDicomNodeForm classes carry the patient ID fields:
      * forms_qr.RemoteDicomNodeForm — the LIVE form used by the QR views
        (/dicom-server/qr/nodes/add/ and /edit/)
      * forms.RemoteDicomNodeForm — the legacy duplicate (kept in sync)
    """
    NODE_FORMS = [QrNodeForm, LegacyNodeForm]

    BASE_DATA = {
        'name': 'FormNode',
        'host': '127.0.0.1',
        'port': '11112',
        'incoming_ae_title': 'TARGET_AE',
        'allow_incoming': 'on',
        'timeout': '30',
        'max_pdu_size': '16384',
        'is_export_destination': 'on',
        'is_primary_export_destination': 'on',
    }

    def _node_form(self, form_cls, **extra):
        return form_cls(dict(self.BASE_DATA, **extra))

    def test_live_form_contains_patient_id_fields(self):
        """The fields must exist on the form classes (not just the model)."""
        for form_cls in self.NODE_FORMS:
            with self.subTest(form=form_cls):
                self.assertIn('patient_id_pattern', form_cls.Meta.fields)
                self.assertIn('patient_id_replacement', form_cls.Meta.fields)

    def test_valid_pair_is_accepted_and_stripped(self):
        for form_cls in self.NODE_FORMS:
            with self.subTest(form=form_cls):
                form = self._node_form(
                    form_cls,
                    name=f'FormNode-{id(form_cls)}',
                    patient_id_pattern=f'  {HOSPITAL_PATTERN}  ',
                    patient_id_replacement=f'  {HOSPITAL_REPLACEMENT}  ')
                self.assertTrue(form.is_valid(), form.errors)
                instance = form.save()
                self.assertEqual(instance.patient_id_pattern, HOSPITAL_PATTERN)
                self.assertEqual(instance.patient_id_replacement, HOSPITAL_REPLACEMENT)
                instance.delete()

    def test_pattern_only_is_rejected(self):
        for form_cls in self.NODE_FORMS:
            with self.subTest(form=form_cls):
                form = self._node_form(form_cls, patient_id_pattern=HOSPITAL_PATTERN)
                self.assertFalse(form.is_valid())
                self.assertIn('patient_id_replacement', form.errors)

    def test_replacement_only_is_rejected(self):
        for form_cls in self.NODE_FORMS:
            with self.subTest(form=form_cls):
                form = self._node_form(form_cls, patient_id_replacement=HOSPITAL_REPLACEMENT)
                self.assertFalse(form.is_valid())
                self.assertIn('patient_id_pattern', form.errors)

    def test_invalid_regex_rejected(self):
        for form_cls in self.NODE_FORMS:
            with self.subTest(form=form_cls):
                form = self._node_form(form_cls, patient_id_pattern='MR/(',
                                       patient_id_replacement='x')
                self.assertFalse(form.is_valid())
                self.assertIn('patient_id_pattern', form.errors)

    def test_blank_fields_are_fine(self):
        for form_cls in self.NODE_FORMS:
            with self.subTest(form=form_cls):
                form = self._node_form(form_cls, patient_id_pattern='',
                                       patient_id_replacement='')
                self.assertTrue(form.is_valid(), form.errors)


# ---------------------------------------------------------------------------
# View-level regression: the rendered add/edit pages must actually contain the
# two inputs (guards against the fields being added to the wrong form class —
# Django templates silently render empty for unknown form fields).
# ---------------------------------------------------------------------------

class PatientIdNodeFormPageTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = User.objects.create_user(username='pid', password='x')
        cls.node = RemoteDicomNode.objects.create(
            name='PidNode', host='127.0.0.1', port=11112,
            incoming_ae_title='TARGET_AE', allow_incoming=True)

    def setUp(self):
        self.client.force_login(self.user)

    def _assert_inputs_present(self, response, label):
        html = response.content.decode()
        self.assertIn('id="id_patient_id_pattern"', html, f'{label}: pattern input missing')
        self.assertIn('id="id_patient_id_replacement"', html, f'{label}: replacement input missing')
        self.assertIn('id="pidSampleInput"', html, f'{label}: preview sample input missing')
        self.assertIn('id="pidPreviewOut"', html, f'{label}: preview output missing')

    def test_add_page_renders_patient_id_inputs(self):
        r = self.client.get(reverse('dicom_server:remote_node_add'))
        self.assertEqual(r.status_code, 200)
        self._assert_inputs_present(r, 'add page')

    def test_edit_page_renders_patient_id_inputs(self):
        r = self.client.get(reverse('dicom_server:remote_node_edit',
                                    kwargs={'node_id': self.node.pk}))
        self.assertEqual(r.status_code, 200)
        self._assert_inputs_present(r, 'edit page')

    def test_post_saves_patient_id_rule(self):
        data = {
            'name': 'PidNodeNew', 'host': '127.0.0.1', 'port': '11112',
            'incoming_ae_title': 'TARGET_AE', 'allow_incoming': 'on',
            'timeout': '30', 'max_pdu_size': '16384',
            'is_export_destination': 'on', 'is_primary_export_destination': 'on',
            'patient_id_pattern': HOSPITAL_PATTERN,
            'patient_id_replacement': HOSPITAL_REPLACEMENT,
            'description': '',
        }
        r = self.client.post(reverse('dicom_server:remote_node_add'), data)
        self.assertEqual(r.status_code, 302, r.content)
        node = RemoteDicomNode.objects.get(name='PidNodeNew')
        self.assertEqual(node.patient_id_pattern, HOSPITAL_PATTERN)
        self.assertEqual(node.patient_id_replacement, HOSPITAL_REPLACEMENT)


class PatientIdPreviewJsTests(SimpleTestCase):
    """
    Regression guard for the browser-side preview converter (pyReplacementToJs
    in remote_node_form.html).

    The original implementation used ``.replace(/\\(\\d)/g, '$$1')``. In JS
    ``String.replace``, the replacement string ``$$1`` means *literal '$' followed
    by literal '1'* — NOT '$' + the captured digit. Every backreference therefore
    became ``$1``, and the preview showed group 1's value for every group
    (e.g. ``MR/35/000112 -> 35_35`` instead of ``35_000112``).

    The fix parses the template explicitly; this test pins the fixed form in.
    (The server-side behavior is unaffected — only the on-page preview was wrong.)
    """

    def test_preview_js_uses_explicit_parsing_not_broken_chained_replace(self):
        from django.template.loader import get_template
        src = get_template('dicom_server/qr/remote_node_form.html').template.source
        # Buggy chained implementation must be gone:
        self.assertNotIn(".replace(/\\\\(\\\\d)/g, '$$1')", src)
        # Fixed explicit parser must be present:
        self.assertIn('function pyReplacementToJs', src)
        self.assertIn("'$' + m[2]", src)                    # \\N -> $N per match
        self.assertIn("'$<' + m[1] + '>'", src)             # \\g<name> -> $<name>
        self.assertIn("out += '\\\\'", src)                 # \\ backslash pair -> literal backslash


# ---------------------------------------------------------------------------
# End-to-end: C-STORE push with a local capture SCP
# ---------------------------------------------------------------------------

def _make_ct_file(tmpdir, sop_uid, patient_id, study_uid='1.2.3.4.5',
                  series_uid='1.2.3.4.5.6'):
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = CTImageStorage
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    file_meta.ImplementingEntityName = 'TEST'
    ds = FileDataset(None, {}, file_meta=file_meta,
                     is_implicit_VR=False, is_little_endian=True)
    ds.SOPClassUID = CTImageStorage
    ds.SOPInstanceUID = sop_uid
    ds.Modality = 'CT'
    ds.PatientID = patient_id
    ds.PatientName = 'Test^Patient'
    ds.StudyInstanceUID = study_uid
    ds.SeriesInstanceUID = series_uid
    ds.InstanceNumber = 1
    path = os.path.join(tmpdir, f'{sop_uid}.dcm')
    ds.save_as(path, enforce_file_format=True)
    return path


def _make_rtstruct_file(tmpdir, sop_uid, patient_id):
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = RTStructureSetStorage
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    file_meta.ImplementingEntityName = 'TEST'
    ds = FileDataset(None, {}, file_meta=file_meta,
                     is_implicit_VR=False, is_little_endian=True)
    ds.SOPClassUID = RTStructureSetStorage
    ds.SOPInstanceUID = sop_uid
    ds.Modality = 'RTSTRUCT'
    ds.PatientID = patient_id
    ds.PatientName = 'Test^Patient'
    ds.StudyInstanceUID = '1.2.3.4.5'
    ds.SeriesInstanceUID = '1.2.3.4.5.6'
    ds.InstanceNumber = 1
    structure_set = Dataset()
    structure_set.StructureSetLabel = 'TEST_LABEL'
    structure_set.StructureSetCreationDate = '20240101'
    structure_set.StructureSetTime = '120000'
    ds.StructureSet = [structure_set]
    path = os.path.join(tmpdir, f'RT_{sop_uid}.dcm')
    ds.save_as(path, enforce_file_format=True)
    return path


class CStorePushPatientIdTransformTests(TestCase):
    """End-to-end: the PatientID on the wire reflects the node's rule."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        DicomServerConfig.objects.update_or_create(
            pk=1, defaults={'ae_title': 'TEST_CALLER', 'host': '127.0.0.1',
                            'port': 11112})
        self.captured = []

        def _store(event):
            self.captured.append(event.dataset)
            response = Dataset()
            response.Status = 0x0000
            return response

        self.server_ae = AE('PID_TARGET')
        self.server_ae.add_supported_context(CTImageStorage)
        self.server_ae.add_supported_context(RTStructureSetStorage)
        self.server = self.server_ae.start_server(
            ('127.0.0.1', 0), block=False,
            evt_handlers=[(evt.EVT_C_STORE, _store)])
        self.addr = self.server.server_address

    def tearDown(self):
        self.server.shutdown()

    def _make_node(self, **kwargs):
        defaults = {
            'name': 'CaptureNode',
            'host': self.addr[0],
            'port': self.addr[1],
            'incoming_ae_title': 'PID_TARGET',
            'is_active': True,
        }
        defaults.update(kwargs)
        return RemoteDicomNode.objects.create(**defaults)

    def test_transformed_patient_id_on_wire_and_disk_untouched(self):
        node = self._make_node(patient_id_pattern=HOSPITAL_PATTERN,
                               patient_id_replacement=HOSPITAL_REPLACEMENT)
        path = _make_ct_file(self.temp_dir, '1.2.3.9.1', 'MR/07/1234567')

        results = send_dicom_files_to_node(node, [path])

        self.assertTrue(results['success'], results)
        self.assertEqual(results['sent_count'], 1)
        self.assertEqual(len(self.captured), 1)
        self.assertEqual(str(self.captured[0].PatientID), '07_1234567')
        # The local file keeps its original Patient ID.
        self.assertEqual(str(dcmread(path).PatientID), 'MR/07/1234567')

    def test_unconfigured_node_sends_original_id(self):
        node = self._make_node()
        path = _make_ct_file(self.temp_dir, '1.2.3.9.2', 'MR/07/1234567')

        results = send_dicom_files_to_node(node, [path])

        self.assertTrue(results['success'], results)
        self.assertEqual(str(self.captured[0].PatientID), 'MR/07/1234567')

    def test_no_match_fails_file_not_sent(self):
        node = self._make_node(patient_id_pattern=HOSPITAL_PATTERN,
                               patient_id_replacement=HOSPITAL_REPLACEMENT)
        path = _make_ct_file(self.temp_dir, '1.2.3.9.3', 'PLAIN123')

        results = send_dicom_files_to_node(node, [path])

        self.assertFalse(results['success'])
        self.assertEqual(results['sent_count'], 0)
        self.assertEqual(results['failed_count'], 1)
        self.assertEqual(len(self.captured), 0)
        self.assertIn('does not fully match', results['details'][0]['error'])

    def test_rtstruct_patient_id_transformed(self):
        node = self._make_node(patient_id_pattern=HOSPITAL_PATTERN,
                               patient_id_replacement=HOSPITAL_REPLACEMENT)
        path = _make_rtstruct_file(self.temp_dir, '1.2.3.9.4', 'MR/07/1234567')

        results = send_dicom_files_to_node(node, [path])

        self.assertTrue(results['success'], results)
        self.assertEqual(str(self.captured[0].PatientID), '07_1234567')
        self.assertEqual(str(dcmread(path).PatientID), 'MR/07/1234567')

    def test_multiple_files_same_patient_all_transformed(self):
        node = self._make_node(patient_id_pattern=HOSPITAL_PATTERN,
                               patient_id_replacement=HOSPITAL_REPLACEMENT)
        paths = [_make_ct_file(self.temp_dir, f'1.2.3.9.10{i}', 'MR/07/1234567')
                 for i in range(3)]

        results = send_dicom_files_to_node(node, paths)

        self.assertTrue(results['success'], results)
        self.assertEqual(results['sent_count'], 3)
        self.assertTrue(all(str(ds.PatientID) == '07_1234567'
                            for ds in self.captured))

    def test_invalid_configured_pattern_aborts_push(self):
        # Bypass model validation on purpose: a corrupt/legacy row.
        node = self._make_node(patient_id_pattern='MR/(',
                               patient_id_replacement='x')
        path = _make_ct_file(self.temp_dir, '1.2.3.9.20', 'MR/07/1234567')

        results = send_dicom_files_to_node(node, [path])

        self.assertFalse(results['success'])
        self.assertEqual(results['sent_count'], 0)
        self.assertEqual(len(self.captured), 0)
        self.assertIn('invalid Patient ID pattern', results['error_message'])

    def test_transaction_log_records_transformed_id(self):
        from dicom_server.models import DicomTransaction
        node = self._make_node(patient_id_pattern=HOSPITAL_PATTERN,
                               patient_id_replacement=HOSPITAL_REPLACEMENT)
        path = _make_ct_file(self.temp_dir, '1.2.3.9.30', 'MR/07/1234567')

        results = send_dicom_files_to_node(node, [path])

        self.assertTrue(results['success'], results)
        txn = DicomTransaction.objects.get(
            sop_instance_uid='1.2.3.9.30', transaction_type='C-STORE')
        self.assertEqual(txn.patient_id, '07_1234567')
