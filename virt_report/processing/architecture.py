"""从社区原始文本中识别处理器架构。"""
from __future__ import annotations

import re
from collections.abc import Iterable


_ARCH_PATTERNS = (
    ("x86", re.compile(
        r"(?<![a-z0-9])(?:x86(?:_64)?|i[3-6]86|amd64|target/i386|kvm[/_-]?x86|"
        r"n?vmx|(?<!h_)svm|tdx|sev(?:-snp)?)(?![a-z0-9])", re.IGNORECASE)),
    ("Arm", re.compile(
        r"(?<![a-z0-9])(?:arm(?:32|64)?|aarch64|target/arm|kvm[/_-]?arm|"
        r"v?gic(?:v?[2-5])?|smmuv[23]|sve2?|sme2?)(?![a-z0-9])", re.IGNORECASE)),
    ("RISC-V", re.compile(
        r"(?<![a-z0-9])(?:risc-v|riscv|target/riscv)(?![a-z0-9])", re.IGNORECASE)),
    ("s390x", re.compile(
        r"(?<![a-z0-9])(?:s390x?|target/s390x)(?![a-z0-9])", re.IGNORECASE)),
    ("PowerPC", re.compile(
        r"(?<![a-z0-9])(?:powerpc(?:64(?:le)?)?|ppc(?:64(?:le)?)?|target/ppc)(?![a-z0-9])", re.IGNORECASE)),
    ("LoongArch", re.compile(
        r"(?<![a-z0-9])(?:loongarch64?|target/loongarch)(?![a-z0-9])", re.IGNORECASE)),
    ("Hexagon", re.compile(
        r"(?<![a-z0-9])(?:hexagon|target/hexagon)(?![a-z0-9])", re.IGNORECASE)),
)

FOCUS_ARCHITECTURES = frozenset({"x86", "Arm"})

_BODY_FEATURES = (
    ("x86", re.compile(r"\b(?:EPT|NPT|VMCS|VMCB|VMX|SVM|APICv|x2APIC|SEV-SNP|TDX)\b", re.I)),
    ("Arm", re.compile(r"\b(?:v?GIC(?:v?[2-5])?|SMMU(?:v[23])?|ICC_[A-Z_0-9]+|VTTBR_EL2)\b", re.I)),
)
_IMPLEMENTATION = re.compile(r"\b(?:map\w*|invalidat\w*|flush\w*|fault\w*|page tables?|TLB|guest|routing|interrupts?|"
                             r"registers?|restore|permissions?|state|trap\w*|inject\w*|vCPU|lock|exits?|boot)\b", re.I)
_ADVERTISEMENT = re.compile(r"\b(?:sponsor|we sell|hiring|recruit|webinar|advertis\w*|subscribe|marketing)\b", re.I)


def evidence_architectures(subjects: list[str], passages: list[str]) -> list[str]:
    labels = set(detect_architectures(subjects))
    for p in passages:
        for sentence in re.split(r"(?<=[.!?;])\s+|\n", p):
            if _ADVERTISEMENT.search(sentence) or not _IMPLEMENTATION.search(sentence):
                continue
            labels.update(k for k, pattern in _BODY_FEATURES if pattern.search(sentence))
            # A bare machine name (e.g. the reviewer's x86 laptop) is not implementation evidence.
            labels.update(detect_architectures(re.findall(
                r"\b(?:x86(?:_64)?|AMD64|arm64|aarch64|Arm|RISC-V|s390x|PowerPC)[ -]+"
                r"(?:guest|vCPU|page table|interrupt|boot|KVM|MMU|TLB|register)s?\b", sentence, re.I)))
    return [name for name, _ in _ARCH_PATTERNS if name in labels]


def normalize_architectures(architectures: Iterable[str]) -> list[str]:
    """统一结构化架构标签，同时兼容旧报告中的 ARM 写法。"""
    normalized: list[str] = []
    for architecture in architectures:
        label = "Arm" if str(architecture).casefold() == "arm" else str(architecture)
        if label and label not in normalized:
            normalized.append(label)
    return normalized


def detect_architectures(parts: Iterable[str | None]) -> list[str]:
    """按固定优先级返回文本中有明确证据的架构名称。"""
    text = "\n".join(part for part in parts if part)
    return [name for name, pattern in _ARCH_PATTERNS if pattern.search(text)]


def focus_priority(architectures: Iterable[str]) -> int:
    """A tie-break within comparable engineering impact, never a relevance filter."""
    labels = normalize_architectures(architectures)
    return 0 if "x86" in labels else 1 if "Arm" in labels else 2
