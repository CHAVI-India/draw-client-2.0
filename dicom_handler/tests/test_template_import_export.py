"""Round-trip tests: AutosegmentationTemplate JSON export -> import,
including the linked additional-structures pipeline."""

import json

from django.test import TestCase

from dicom_handler.models import (
    AutosegmentationModel,
    AutosegmentationStructure,
    AutosegmentationTemplate,
    StructureProperties,
)
from dicom_handler.serialization import (
    import_template,
    export_template,
    template_summary,
    validate_template,
)
from dicom_handler.utils.template_pipeline import template_pipeline_name
from rule_based_segmentation.models import SegmentationPipeline
from rule_based_segmentation.utils.pipeline_persistence import save_pipeline_from_dict
from .ie_fixtures import make_template


def build_pipeline_for(template, user=None):
    """Create a non-trivial pipeline (MARGIN + OVERLAP + BOOLEAN + CLEANUP)
    through the canonical save path, then link it to the template."""
    data = {
        "name": template_pipeline_name(template),
        "description": "test pipeline",
        "is_public": False,
        "structures": [
            {"name": "brain", "color": "#FF0000", "roi_type": "ORGAN"},
        ],
        "rules": [
            {
                "rule_type": "MARGIN",
                "name": "brain_margin",
                "output_action": "CREATE_NEW",
                "output_color": "#00FF00",
                "output_roi_type": "ORGAN",
                "config": {
                    "variant": "UNIFORM",
                    "source": "brain",
                    "margin_mm": 5.0,
                    "kernel_type": "ball",
                    "margin_l_mm": 3.0,
                },
            },
            {
                "rule_type": "OVERLAP",
                "name": "brain_overlap",
                "output_action": "INTERMEDIATE",
                "output_color": "#0000FF",
                "output_roi_type": "ORGAN",
                "config": {"source": "brain_margin", "others": ["brain"]},
            },
            {
                "rule_type": "BOOLEAN",
                "name": "bool_final",
                "output_action": "CREATE_NEW",
                "output_color": "#FFFF00",
                "output_roi_type": "ORGAN",
                "config": {
                    "operation": "SUBTRACT",
                    "operands": [
                        {"name": "brain_overlap"},
                        {"operation": "UNION", "operands": [{"name": "brain"}]},
                    ],
                },
            },
            {
                "rule_type": "CLEANUP",
                "name": "final_clean",
                "output_action": "CREATE_NEW",
                "output_color": "#FF00FF",
                "output_roi_type": "ORGAN",
                "config": {
                    "operation": "KEEP_LARGEST_COMPONENT",
                    "source": "bool_final",
                    "min_size_mm3": 100.0,
                },
            },
        ],
    }
    pipeline = save_pipeline_from_dict(data, user)
    pipeline.is_public = False
    pipeline.is_active = True
    pipeline.save()
    template.additional_structures_pipeline = pipeline
    template.save()
    return pipeline


class ExportTemplateTest(TestCase):
    def test_export_shape(self):
        template = make_template("CNS Template")
        build_pipeline_for(template)

        payload = json.loads(export_template(template))

        self.assertEqual(payload["format"], "draw-client-template")
        self.assertEqual(payload["version"], 1)
        self.assertEqual(payload["template"]["name"], "CNS Template")
        self.assertEqual(payload["template"]["description"], "desc")

        self.assertEqual(len(payload["models"]), 1)
        model = payload["models"][0]
        self.assertEqual(model["model_id"], 42)
        self.assertEqual(model["name"], "OARModel")
        self.assertEqual(model["config"], "3d_fullres")
        self.assertEqual(model["trainer_name"], "nnUNetTrainerNoMirroring")
        self.assertEqual(model["postprocess"], "pp/postprocessing.pkl")
        self.assertEqual(len(model["structures"]), 1)
        structure = model["structures"][0]
        self.assertEqual(structure["map_id"], 1)
        self.assertEqual(structure["name"], "brain")
        self.assertEqual(structure["properties"]["roi_label"], "BRAIN")
        self.assertEqual(structure["properties"]["rt_roi_interpreted_type"], "ORGAN")
        self.assertEqual(structure["properties"]["roi_display_color"], "255\\0\\0")

        pipeline = payload["pipeline"]
        self.assertIsNotNone(pipeline)
        self.assertEqual(pipeline["is_public"], False)
        self.assertEqual(len(pipeline["rules"]), 4)
        self.assertEqual(pipeline["rules"][0]["rule_type"], "MARGIN")
        self.assertEqual(pipeline["rules"][0]["config"]["margin_mm"], 5.0)
        self.assertEqual(pipeline["rules"][2]["config"]["operation"], "SUBTRACT")

    def test_export_without_pipeline(self):
        template = make_template("Plain")
        payload = json.loads(export_template(template))
        self.assertIsNone(payload["pipeline"])


class ImportTemplateTest(TestCase):
    def test_round_trip_full(self):
        template = make_template("GYN")
        build_pipeline_for(template)

        payload = json.loads(export_template(template))
        self.assertEqual(validate_template(payload), [])

        new_template = import_template(payload)

        self.assertNotEqual(new_template.id, template.id)
        self.assertEqual(new_template.template_name, "GYN")
        self.assertEqual(new_template.template_description, "desc")

        # models / structures / properties
        old_models = AutosegmentationModel.objects.filter(autosegmentation_template_name=template)
        new_models = AutosegmentationModel.objects.filter(autosegmentation_template_name=new_template)
        self.assertEqual(new_models.count(), old_models.count())
        for old_m, new_m in zip(old_models, new_models):
            self.assertEqual(new_m.name, old_m.name)
            self.assertEqual(new_m.model_id, old_m.model_id)
            old_structures = AutosegmentationStructure.objects.filter(autosegmentation_model=old_m)
            new_structures = AutosegmentationStructure.objects.filter(autosegmentation_model=new_m)
            self.assertEqual(new_structures.count(), old_structures.count())
            for old_s, new_s in zip(old_structures, new_structures):
                self.assertEqual(new_s.name, old_s.name)
                old_props = StructureProperties.objects.filter(autosegmentation_structure=old_s).first()
                new_props = StructureProperties.objects.filter(autosegmentation_structure=new_s).first()
                self.assertIsNotNone(new_props)
                self.assertEqual(new_props.roi_label, old_props.roi_label)
                self.assertEqual(new_props.rt_roi_interpreted_type, old_props.rt_roi_interpreted_type)
                self.assertEqual(new_props.roi_display_color, old_props.roi_display_color)

        # pipeline
        new_pipeline = new_template.additional_structures_pipeline
        self.assertIsNotNone(new_pipeline)
        self.assertNotEqual(new_pipeline.id, template.additional_structures_pipeline.id)
        # fixed convention name applied
        self.assertEqual(new_pipeline.name, template_pipeline_name(new_template))
        self.assertFalse(new_pipeline.is_public)
        self.assertTrue(new_pipeline.is_active)

        old_rules = list(template.additional_structures_pipeline.rules.all().order_by("order"))
        new_rules = list(new_pipeline.rules.all().order_by("order"))
        self.assertEqual(len(new_rules), len(old_rules))
        for old_r, new_r in zip(old_rules, new_rules):
            self.assertEqual(new_r.rule_type, old_r.rule_type)
            self.assertEqual(new_r.name, old_r.name)
            self.assertEqual(new_r.output_action, old_r.output_action)
            self.assertEqual(new_r.output_roi_type, old_r.output_roi_type)
            # colors round-trip through hex normalization on both sides
            self.assertEqual(new_r.output_color, old_r.output_color)

        # spot-check config values
        old_margin = old_rules[0].margin_config
        new_margin = new_rules[0].margin_config
        self.assertEqual(new_margin.margin_mm, old_margin.margin_mm)
        self.assertEqual(new_margin.margin_l_mm, old_margin.margin_l_mm)

        old_overlap = old_rules[1].overlap_config
        new_overlap = new_rules[1].overlap_config
        self.assertEqual(
            [o.other_roi for o in new_overlap.others.all().order_by("order")],
            [o.other_roi for o in old_overlap.others.all().order_by("order")],
        )

        old_bool = old_rules[2].boolean_nodes.filter(parent=None).first()
        new_bool = new_rules[2].boolean_nodes.filter(parent=None).first()
        self.assertEqual(new_bool.operation_type, old_bool.operation_type)
        self.assertEqual(new_bool.children.count(), old_bool.children.count())

    def test_import_without_pipeline(self):
        template = make_template("NoPipe")
        payload = json.loads(export_template(template))
        new_template = import_template(payload)
        self.assertIsNone(new_template.additional_structures_pipeline)

    def test_import_empty_template(self):
        payload = {
            "format": "draw-client-template",
            "version": 1,
            "template": {"name": "EmptyTpl", "description": ""},
            "models": [],
            "pipeline": None,
        }
        self.assertEqual(validate_template(payload), [])
        tpl = import_template(payload)
        self.assertEqual(tpl.template_name, "EmptyTpl")
        self.assertEqual(
            AutosegmentationModel.objects.filter(autosegmentation_template_name=tpl).count(), 0
        )

    def test_import_pipeline_atomic_rollback(self):
        """A structurally-valid pipeline with duplicate output names fails the
        canonical save validation; the whole import (template + models) must
        roll back."""
        template = make_template("Atomic")
        build_pipeline_for(template)
        payload = json.loads(export_template(template))
        payload["pipeline"]["rules"] = [
            {
                "rule_type": "MARGIN", "name": "dup", "output_action": "CREATE_NEW",
                "output_color": "#FF0000", "output_roi_type": "ORGAN",
                "config": {"variant": "UNIFORM", "source": "brain", "margin_mm": 1.0},
            },
            {
                "rule_type": "MARGIN", "name": "dup", "output_action": "CREATE_NEW",
                "output_color": "#00FF00", "output_roi_type": "ORGAN",
                "config": {"variant": "UNIFORM", "source": "brain", "margin_mm": 2.0},
            },
        ]
        # The structural validator does not catch duplicate output names; the
        # canonical save_pipeline_from_dict does, at save time.

        before_templates = AutosegmentationTemplate.objects.count()
        before_models = AutosegmentationModel.objects.count()
        before_pipelines = SegmentationPipeline.objects.count()

        with self.assertRaises(ValueError):
            import_template(payload)

        self.assertEqual(AutosegmentationTemplate.objects.count(), before_templates)
        self.assertEqual(AutosegmentationModel.objects.count(), before_models)
        self.assertEqual(SegmentationPipeline.objects.count(), before_pipelines)

    def test_bad_color_rejected(self):
        template = make_template("Color")
        payload = json.loads(export_template(template))
        payload["models"][0]["structures"][0]["properties"]["roi_display_color"] = "255\\0"
        issues = [i for i in validate_template(payload) if i.severity == "error"]
        self.assertTrue(any("roi_display_color" in i.path for i in issues))

    def test_bad_roi_type_rejected(self):
        template = make_template("RoiType")
        payload = json.loads(export_template(template))
        payload["models"][0]["structures"][0]["properties"]["rt_roi_interpreted_type"] = "BOGUS"
        issues = [i for i in validate_template(payload) if i.severity == "error"]
        self.assertTrue(any("rt_roi_interpreted_type" in i.path for i in issues))

    def test_summary_counts(self):
        template = make_template("SumTpl")
        build_pipeline_for(template)
        summary = template_summary(json.loads(export_template(template)))
        self.assertEqual(summary["name"], "SumTpl")
        self.assertEqual(summary["model_count"], 1)
        self.assertEqual(summary["structure_count"], 1)
        self.assertTrue(summary["has_pipeline"])
        self.assertEqual(summary["pipeline_rule_count"], 4)
