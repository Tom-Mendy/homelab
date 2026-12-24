#!/usr/bin/env python3
"""Tests for check-image-updates.py without registry access."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("check-image-updates.py")
SPEC = importlib.util.spec_from_file_location("check_image_updates", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class FakeCrane:
    def __init__(
        self,
        tags_map: dict[str, list[str]] | None = None,
        digest_map: dict[str, str] | None = None,
    ) -> None:
        self.tags_map = tags_map or {}
        self.digest_map = digest_map or {}
        self.tags_calls: list[str] = []
        self.digest_calls: list[str] = []

    def tags(self, repository: str) -> list[str]:
        self.tags_calls.append(repository)
        return self.tags_map.get(repository, ["1.2.3", "1.3.0", "2.0.0"])

    def digest(self, reference: str) -> str:
        self.digest_calls.append(reference)
        return self.digest_map.get(reference, "sha256:" + "1" * 64)


class ImageUpdateTests(unittest.TestCase):
    def test_separate_repository_tag_and_digest_are_one_pinned_image(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            values = root / "kubernetes/portfolio/values.yaml"
            values.parent.mkdir(parents=True)
            values.write_text(
                "image:\n"
                "  repository: harbor.example.com/portfolio/portfolio "
                '# {"$imagepolicy": "flux-system:portfolio:name"}\n'
                "  tag: latest "
                '# {"$imagepolicy": "flux-system:portfolio:tag"}\n'
                "  digest: sha256:" + "0" * 64 + " "
                '# {"$imagepolicy": "flux-system:portfolio:digest"}\n',
                encoding="utf-8",
            )

            uses = MODULE.collect_images(root / "kubernetes", base_dir=root)

            self.assertEqual(len(uses), 1)
            self.assertEqual(
                uses[0].reference.full_reference,
                "harbor.example.com/portfolio/portfolio:latest@sha256:"
                + "0" * 64,
            )
            self.assertEqual(uses[0].value_kind, "digest")
            self.assertEqual(uses[0].source_key, "image.digest")
            self.assertTrue(uses[0].flux_managed)

    def test_repository_override_config_contains_newt_mapping(self) -> None:
        overrides = MODULE.load_overrides(
            SCRIPT.with_name("image-update-overrides.json")
        )

        self.assertIn(
            MODULE.RepositoryOverride(
                "kubernetes/newt/values.yaml",
                "global.image.tag",
                "docker.io/fosrl/newt",
            ),
            overrides,
        )
        self.assertIn(
            MODULE.RepositoryOverride(
                "kubernetes/newt/upstream-values.yaml",
                "global.image.tag",
                "docker.io/fosrl/newt",
            ),
            overrides,
        )

    def test_newt_external_repository_override(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            values = root / "kubernetes/newt/values.yaml"
            values.parent.mkdir(parents=True)
            values.write_text(
                "global:\n  image:\n    tag: 1.2.3@sha256:" + "0" * 64 + "\n",
                encoding="utf-8",
            )
            override = MODULE.RepositoryOverride(
                "kubernetes/newt/values.yaml",
                "global.image.tag",
                "docker.io/fosrl/newt",
            )

            uses = MODULE.collect_images(root / "kubernetes", [override], root)

            self.assertEqual(len(uses), 1)
            self.assertEqual(
                uses[0].reference.repository,
                "docker.io/fosrl/newt",
            )
            self.assertEqual(uses[0].source_key, "global.image.tag")
            self.assertEqual(uses[0].value_kind, "tag")

    def test_override_binds_separate_tag_and_digest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            values = root / "kubernetes/newt/upstream-values.yaml"
            values.parent.mkdir(parents=True)
            values.write_text(
                "global:\n"
                "  image:\n"
                "    tag: 1.19.0\n"
                "    digest: sha256:" + "a" * 64 + "\n",
                encoding="utf-8",
            )
            override = MODULE.RepositoryOverride(
                "kubernetes/newt/upstream-values.yaml",
                "global.image.tag",
                "docker.io/fosrl/newt",
            )

            uses = MODULE.collect_images(root / "kubernetes", [override], root)

            self.assertEqual(len(uses), 1)
            self.assertEqual(
                uses[0].reference.full_reference,
                "docker.io/fosrl/newt:1.19.0@sha256:" + "a" * 64,
            )
            self.assertTrue(uses[0].has_separate_tag_and_digest)

    def test_newer_compatible_tag_has_copyable_tag_value(self) -> None:
        use = MODULE.ImageUse(
            MODULE.ImageReference("example/app", "1.2.3", "sha256:" + "0" * 64),
            [MODULE.Location("values.yaml", 4)],
            "tag",
            "image.tag",
        )

        result = MODULE.check_image(use, FakeCrane(), allow_major=False)

        self.assertEqual(result["status"], "outdated")
        self.assertEqual(result["update_type"], "minor")
        self.assertEqual(result["replacement"], "1.3.0@sha256:" + "1" * 64)
        self.assertEqual(result["latest"], "example/app:1.3.0@sha256:" + "1" * 64)
        self.assertEqual(result["available_major_tag"], "2.0.0")

    def test_major_upgrade_requires_explicit_flag(self) -> None:
        self.assertEqual(
            MODULE.choose_tag("1.2.3", ["1.3.0", "2.0.0"], False),
            "1.3.0",
        )
        self.assertEqual(
            MODULE.choose_tag("1.2.3", ["1.3.0", "2.0.0"], True),
            "2.0.0",
        )

    def test_registry_repository_tag_and_sha_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            values = root / "kubernetes/prometheus/values.yaml"
            values.parent.mkdir(parents=True)
            values.write_text(
                "kube-state-metrics:\n"
                "  image:\n"
                "    registry: registry.k8s.io\n"
                "    repository: kube-state-metrics/kube-state-metrics\n"
                "    tag: v2.20.0\n"
                "    sha: sha256:" + "b" * 64 + "\n",
                encoding="utf-8",
            )

            uses = MODULE.collect_images(root / "kubernetes", base_dir=root)

            self.assertEqual(len(uses), 1)
            self.assertEqual(
                uses[0].reference.full_reference,
                "registry.k8s.io/kube-state-metrics/kube-state-metrics:v2.20.0@sha256:"
                + "b" * 64,
            )
            self.assertTrue(uses[0].has_separate_tag_and_digest)

    def test_cnpg_imagename_custom_images_oci_volumes_kustomize_and_patches(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            k8s = root / "kubernetes"
            k8s.mkdir()

            (k8s / "postgres.yaml").write_text(
                "apiVersion: postgresql.cnpg.io/v1\n"
                "kind: Cluster\n"
                "spec:\n"
                "  imageName: ghcr.io/cloudnative-pg/postgresql:19.0-standard-trixie@sha256:"
                + "1" * 64
                + "\n",
                encoding="utf-8",
            )
            (k8s / "matrix.yaml").write_text(
                "rtc:\n"
                "  livekitImage: livekit/livekit-server:v1.13.11@sha256:" + "2" * 64 + "\n"
                "  jwtImage: ghcr.io/element-hq/lk-jwt-service:0.9.0@sha256:" + "3" * 64 + "\n",
                encoding="utf-8",
            )
            (k8s / "cron.yaml").write_text(
                "volumes:\n"
                "  - name: tools-talos\n"
                "    image:\n"
                "      reference: ghcr.io/siderolabs/talosctl:v1.14.6@sha256:" + "4" * 64 + "\n",
                encoding="utf-8",
            )
            (k8s / "kustomization.yaml").write_text(
                "apiVersion: kustomize.config.k8s.io/v1beta1\n"
                "kind: Kustomization\n"
                "images:\n"
                "  - name: quay.io/metallb/controller\n"
                "    newTag: v0.16.2\n"
                "    digest: sha256:" + "5" * 64 + "\n"
                "patches:\n"
                "  - patch: |\n"
                "      - op: replace\n"
                "        path: /spec/containers/0/image\n"
                "        value: docker.io/library/postgres:19-alpine@sha256:" + "6" * 64 + "\n",
                encoding="utf-8",
            )
            (k8s / "flux.yaml").write_text(
                "apiVersion: image.toolkit.fluxcd.io/v1\n"
                "kind: ImageRepository\n"
                "spec:\n"
                "  image: harbor.example.com/portfolio/portfolio\n",
                encoding="utf-8",
            )

            uses = MODULE.collect_images(k8s, base_dir=root)
            refs = {u.reference.full_reference for u in uses}

            self.assertIn(
                "ghcr.io/cloudnative-pg/postgresql:19.0-standard-trixie@sha256:" + "1" * 64,
                refs,
            )
            self.assertIn("livekit/livekit-server:v1.13.11@sha256:" + "2" * 64, refs)
            self.assertIn("ghcr.io/element-hq/lk-jwt-service:0.9.0@sha256:" + "3" * 64, refs)
            self.assertIn("ghcr.io/siderolabs/talosctl:v1.14.6@sha256:" + "4" * 64, refs)
            self.assertIn("quay.io/metallb/controller:v0.16.2@sha256:" + "5" * 64, refs)
            self.assertIn("docker.io/library/postgres:19-alpine@sha256:" + "6" * 64, refs)
            self.assertNotIn("harbor.example.com/portfolio/portfolio:latest", refs)

    def test_json_manifests_scanned_and_schemas_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            k8s = root / "kubernetes"
            k8s.mkdir()

            (k8s / "deployment.json").write_text(
                json.dumps(
                    {
                        "apiVersion": "apps/v1",
                        "kind": "Deployment",
                        "spec": {
                            "template": {
                                "spec": {
                                    "containers": [
                                        {
                                            "name": "app",
                                            "image": "spx01/blocky:v0.35.0@sha256:" + "a" * 64,
                                        }
                                    ]
                                }
                            }
                        },
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            (k8s / "traefik-values.json").write_text(
                json.dumps(
                    {
                        "image": {
                            "registry": "mirror.gcr.io",
                            "repository": "library/traefik",
                            "tag": "v3.7.17@sha256:" + "b" * 64,
                        }
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            (k8s / "values.schema.json").write_text(
                json.dumps({"properties": {"image": "should/be/ignored:1.0.0"}}),
                encoding="utf-8",
            )

            uses = MODULE.collect_images(k8s, base_dir=root)
            refs = {u.reference.full_reference for u in uses}

            self.assertEqual(
                refs,
                {
                    "spx01/blocky:v0.35.0@sha256:" + "a" * 64,
                    "mirror.gcr.io/library/traefik:v3.7.17@sha256:" + "b" * 64,
                },
            )

    def test_version_selection_for_linuxserver_two_part_and_variants(self) -> None:
        # 4-part LinuxServer tag with -lsNNN revision
        self.assertEqual(
            MODULE.choose_tag(
                "7.0.3.10918-ls329",
                ["7.0.3.10918-ls329", "7.1.2.11103-ls332", "nightly-7.2.0.11120-ls44", "7.1.2"],
                allow_major=False,
            ),
            "7.1.2.11103-ls332",
        )
        # Same version, higher -ls revision
        self.assertEqual(
            MODULE.choose_tag(
                "4.0.20.3014-ls7",
                ["4.0.20.3014-ls7", "4.0.20.3014-ls329"],
                allow_major=False,
            ),
            "4.0.20.3014-ls329",
        )
        # Variant suffix preserved and prereleases excluded
        self.assertEqual(
            MODULE.choose_tag(
                "3.14.11-alpine3.25",
                ["3.14.11-alpine3.25", "3.15.3-alpine3.25", "3.15.3-alpine", "3.16.0-rc1-alpine3.25"],
                allow_major=False,
            ),
            "3.15.3-alpine3.25",
        )
        # Precision preserved: 1-part tag stays 1-part
        self.assertEqual(
            MODULE.choose_tag(
                "19-alpine",
                ["19-alpine", "19.2-alpine", "20-alpine"],
                allow_major=False,
            ),
            "19-alpine",
        )
        self.assertEqual(
            MODULE.choose_tag(
                "19-alpine",
                ["19-alpine", "19.2-alpine", "20-alpine"],
                allow_major=True,
            ),
            "20-alpine",
        )

    def test_non_versioned_tag_skips_crane_ls(self) -> None:
        crane = FakeCrane(
            digest_map={"docker:dind": "sha256:" + "9" * 64}
        )
        use = MODULE.ImageUse(
            MODULE.ImageReference("docker", "dind", "sha256:" + "0" * 64),
            [MODULE.Location("values.yaml", 10)],
            "tag",
            "dind.image.tag",
        )

        result = MODULE.check_image(use, crane, allow_major=False)

        self.assertEqual(crane.tags_calls, [])
        self.assertEqual(crane.digest_calls, ["docker:dind"])
        self.assertEqual(result["status"], "outdated")
        self.assertEqual(result["update_type"], "digest")

    def test_digest_only_reference_marked_untracked_when_not_latest(self) -> None:
        crane = FakeCrane(
            digest_map={"docker.io/library/python:latest": "sha256:" + "f" * 64}
        )
        ref = MODULE.parse_reference("docker.io/library/python@sha256:" + "0" * 64)
        assert ref is not None
        self.assertTrue(ref.is_digest_only)
        use = MODULE.ImageUse(ref, [MODULE.Location("values.yaml", 69)], "image", None)

        result = MODULE.check_image(use, crane, allow_major=False)

        self.assertEqual(result["status"], "untracked")
        self.assertEqual(crane.tags_calls, [])

    def test_drift_detection_canonicalizes_docker_hub_names(self) -> None:
        use_a = MODULE.ImageUse(
            MODULE.ImageReference("busybox", "1.38.0", "sha256:" + "a" * 64),
            [MODULE.Location("a.yaml", 1)],
            "image",
            None,
        )
        use_b = MODULE.ImageUse(
            MODULE.ImageReference("docker.io/library/busybox", "1.38.0", "sha256:" + "b" * 64),
            [MODULE.Location("b.yaml", 2)],
            "image",
            None,
        )

        drift = MODULE.detect_drift([use_a, use_b])

        self.assertEqual(len(drift), 1)
        self.assertEqual(drift[0]["repository"], "docker.io/library/busybox")

    def test_compute_file_updates_edits_yaml_json_and_skips_flux_managed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            k8s = root / "kubernetes"
            k8s.mkdir()

            prom = k8s / "prometheus.yaml"
            prom.write_text(
                "image:\n"
                "  registry: registry.k8s.io\n"
                "  repository: kube-state-metrics/kube-state-metrics\n"
                "  tag: v2.20.0\n"
                "  sha: sha256:" + "0" * 64 + "\n",
                encoding="utf-8",
            )
            deploy_json = k8s / "deployment.json"
            deploy_json.write_text(
                '{\n  "image": "spx01/blocky:v0.35.0@sha256:' + "0" * 64 + '"\n}\n',
                encoding="utf-8",
            )
            flux_vals = k8s / "portfolio.yaml"
            flux_vals.write_text(
                "image:\n"
                '  repository: harbor.example.com/portfolio/portfolio # {"$imagepolicy": "flux-system:portfolio:name"}\n'
                '  tag: latest # {"$imagepolicy": "flux-system:portfolio:tag"}\n'
                "  digest: sha256:" + "0" * 64 + ' # {"$imagepolicy": "flux-system:portfolio:digest"}\n',
                encoding="utf-8",
            )

            uses = MODULE.collect_images(k8s, base_dir=root)
            crane = FakeCrane(
                tags_map={
                    "registry.k8s.io/kube-state-metrics/kube-state-metrics": ["v2.20.0", "v2.21.0"],
                    "spx01/blocky": ["v0.35.0", "v0.39.0"],
                },
                digest_map={
                    "registry.k8s.io/kube-state-metrics/kube-state-metrics:v2.21.0": "sha256:" + "1" * 64,
                    "spx01/blocky:v0.39.0": "sha256:" + "2" * 64,
                    "harbor.example.com/portfolio/portfolio:latest": "sha256:" + "3" * 64,
                },
            )
            pairs = [(u, MODULE.check_image(u, crane, allow_major=False)) for u in uses]

            changed, notes = MODULE.compute_file_updates(pairs, repo_root=root)

            self.assertIn(prom, changed)
            self.assertIn("  tag: v2.21.0\n", changed[prom][1])
            self.assertIn("  sha: sha256:" + "1" * 64 + "\n", changed[prom][1])

            self.assertIn(deploy_json, changed)
            self.assertIn(
                '"image": "spx01/blocky:v0.39.0@sha256:' + "2" * 64 + '"',
                changed[deploy_json][1],
            )

            self.assertNotIn(flux_vals, changed)
            self.assertTrue(any("Flux-managed" in note for note in notes))

    def test_extract_crane_error_and_classification(self) -> None:
        stderr = (
            "2026/12/24 22:43:14 HEAD request failed, falling back on GET\n"
            "Error: GET https://harbor.example.com/v2/app/manifests/latest: "
            "UNAUTHORIZED: authentication required\n"
        )
        msg = MODULE._extract_crane_error(stderr, "", 1)
        self.assertTrue(msg.startswith("Error: GET"))
        self.assertEqual(MODULE.classify_registry_error(msg), "auth_required")

    def test_offline_cli_json_output(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            k8s = root / "kubernetes"
            k8s.mkdir()
            (k8s / "app.yaml").write_text(
                "containers:\n  - image: nginx:1.27.0\n",
                encoding="utf-8",
            )
            cfg = root / "overrides.json"
            cfg.write_text('{"overrides": []}', encoding="utf-8")

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = MODULE.main(
                    ["--path", str(k8s), "--config", str(cfg), "--offline", "--json"]
                )

            self.assertEqual(code, 1)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["summary"]["outdated"], 1)
            self.assertEqual(payload["images"][0]["update_type"], "unpinned")


if __name__ == "__main__":
    unittest.main()
