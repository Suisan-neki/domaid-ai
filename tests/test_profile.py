from pathlib import Path

import pytest

from domaid_ai import corpus as corpus_module
from domaid_ai.profile import Manifest, ManifestError, ProfileRequest, dependency_names, profile

REPO_CATALOG = corpus_module.load_catalog(Path(__file__).resolve().parents[1] / "corpus")


@pytest.mark.parametrize(
    ("path", "text", "names"),
    [
        (
            "web/package.json",
            '{"dependencies": {"@medplum/fhirtypes": "1"}, "devDependencies": {"vitest": "1"}}',
            ["@medplum/fhirtypes", "vitest"],
        ),
        (
            "pyproject.toml",
            '[project]\ndependencies = ["fhir.resources>=7", "httpx"]\n'
            '[project.optional-dependencies]\nimg = ["pydicom"]\n[dependency-groups]\ndev = ["pytest"]\n',
            ["fhir.resources", "httpx", "pydicom", "pytest"],
        ),
        (
            "Cargo.toml",
            '[dependencies]\nserde = "1"\n[target.\'cfg(unix)\'.dev-dependencies]\ndicom-object = "0.8"\n',
            ["serde", "dicom-object"],
        ),
        (
            "requirements-dev.txt",
            "# comment\nstripe==9\n-r base.txt\nhl7apy  # parser\n",
            ["stripe", "hl7apy"],
        ),
        (
            "go.mod",
            "module x\n\nrequire github.com/stripe/stripe-go/v82 v82.0.0\nrequire (\n\tgithub.com/a/b v1 // c\n)\n",
            ["github.com/stripe/stripe-go/v82", "github.com/a/b"],
        ),
    ],
)
def test_dependency_names_are_read_from_each_supported_manifest(path, text, names):
    assert dependency_names(Manifest(path=path, text=text)) == names


@pytest.mark.parametrize(("path", "text"), [("package.json", "{"), ("pom.xml", "<project/>")])
def test_broken_or_unsupported_manifests_are_refused(path, text):
    with pytest.raises(ManifestError):
        dependency_names(Manifest(path=path, text=text))


def test_a_medical_repository_is_profiled_with_evidence_and_selects_the_medical_documents():
    request = ProfileRequest(
        summary="診療所の予約と問診票を管理する",
        paths=["src/patients/list.ts", "README.md"],
        manifests=[Manifest(path="package.json", text='{"dependencies": {"@medplum/fhirtypes": "1"}}')],
    )
    result = profile(request, REPO_CATALOG)
    assert result["status"] == "candidate" and result["method"] == "rules"
    [trait] = result["traits"]
    assert trait["id"] == "health_data"
    assert {(e["kind"], e["signal"], e["ref"]) for e in trait["evidence"]} == {
        ("packages", "fhir", "package.json"),
        ("packages", "medplum", "package.json"),
        ("paths", "patient", "src/patients/list.ts"),
        ("words", "診療", "summary"),
        ("words", "診療所", "summary"),
    }
    assert "mhlw-security" in result["sources"]["applicable"]
    # 医療機器の特徴は推定していないので、医療機器だけを条件にする文書は外れる。
    assert result["sources"]["not_applicable"] == [
        {"source_id": "mhlw-device-cyber", "applies_when": ["medical_device"]}
    ]
    assert result["uncovered_traits"] == []


def test_a_repository_with_no_signal_uses_only_common_documents():
    request = ProfileRequest(
        summary="社内の備品の貸し出しを記録する",
        paths=["src/xfhir.rs", "src/epatient.rs"],  # 語の途中に当たっても手がかりにしない
        manifests=[Manifest(path="Cargo.toml", text='[dependencies]\naxum = "0.8"\n')],
    )
    result = profile(request, REPO_CATALOG)
    assert result["traits"] == []
    applicable = set(result["sources"]["applicable"])
    assert applicable == {s.id for s in REPO_CATALOG.sources if s.domain == "common"}


def test_a_trait_without_documents_is_reported_and_unreadable_manifests_do_not_stop_the_profile():
    request = ProfileRequest(
        summary="会員制の通販サイト",
        manifests=[
            Manifest(path="package.json", text='{"dependencies": {"stripe": "1"}}'),
            Manifest(path="pom.xml", text="<project/>"),
        ],
    )
    result = profile(request, REPO_CATALOG)
    assert [t["id"] for t in result["traits"]] == ["payment"]
    assert result["uncovered_traits"] == [{"id": "payment", "label": "決済やクレジットカードの情報を扱う"}]
    assert [s["path"] for s in result["manifests_skipped"]] == ["pom.xml"]


def test_profile_rejects_unknown_fields():
    with pytest.raises(ValueError):
        ProfileRequest.model_validate({"summary": "s", "readme": "x"})
