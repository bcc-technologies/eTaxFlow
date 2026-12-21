"""DGII e-CF protocol XML message builders (Tipo 31, Tipo 32, RFCE, Tipo 33, Tipo 34, ANECF, ARECF, ACECF)."""

from .acecf import ACECFPayload, build_acecf_xml
from .anecf import ANECFItem, ANECFPayload, ANECFSequenceRange, build_anecf_xml
from .arecf import ARECFPayload, build_arecf_xml
from .ecf_types import (
    ECFBuilderError,
    ECFReferenceInfo,
    RFCE_MAX_AMOUNT_DOP,
    build_rfce_xml,
    build_tipo31_xml,
    build_tipo32_xml,
    build_tipo33_xml,
    build_tipo34_xml,
)

__all__ = [
    "ACECFPayload",
    "ANECFItem",
    "ANECFPayload",
    "ANECFSequenceRange",
    "ARECFPayload",
    "ECFBuilderError",
    "ECFReferenceInfo",
    "RFCE_MAX_AMOUNT_DOP",
    "build_acecf_xml",
    "build_anecf_xml",
    "build_arecf_xml",
    "build_rfce_xml",
    "build_tipo31_xml",
    "build_tipo32_xml",
    "build_tipo33_xml",
    "build_tipo34_xml",
]
