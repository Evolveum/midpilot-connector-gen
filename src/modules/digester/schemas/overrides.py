# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Request bodies of the PUT endpoints that replace digester results.

midPoint restores a session through these endpoints, so a field accepts everything that the GET
endpoints return and everything that midPoint sends. midPoint writes ``null`` for a value it does
not have, and the text ``"null"`` for a missing ``docId``, ``type``, ``format`` or ``description``.

The result models stay separate and tolerant, because they read LLM output and stored data.
"""

from typing import Annotated, Any, Dict, List, Optional, Union

from pydantic import AfterValidator, AliasChoices, BaseModel, ConfigDict, Discriminator, Field, Tag, field_validator

from src.core.schema import StrictRequestModel
from src.modules.digester.enums import ConfidenceLevel, EndpointMethod, EndpointType, RelevantLevel
from src.modules.digester.schemas.attributes import SqlContext, SqlForeignKey
from src.modules.digester.schemas.endpoints import (
    EndpointRequestParameter,
    EndpointSuggestedUse,
    ExtractedConnectivityEndpointInfo,
)
from src.modules.digester.schemas.metadata import API_TYPE_ALIASES, InfoMetadataBase, SqlAvailabilityInfo
from src.modules.digester.schemas.relations import RelationRecord
from src.modules.digester.schemas.scim import (
    ScimAuthenticationScheme,
    ScimBulkFeature,
    ScimFilterFeature,
    ScimServiceProviderConfig,
    ScimServiceProviderMeta,
    ScimSupportedFeature,
)
from src.shared.enums import ApiType, DetectionSource, ProtocolAvailability

# --- Documentation references ---


class RelevantSequenceOverride(StrictRequestModel):
    start_sequence: Optional[str] = None
    end_sequence: Optional[str] = None


class RelevantDocumentationOverride(StrictRequestModel):
    """Reference to a documentation chunk. A reference to an unknown chunk is not stored."""

    doc_id: Optional[str] = None
    chunk_id: Optional[str] = None
    relevant_sequence: Optional[RelevantSequenceOverride] = None


class AttributeSequenceOverride(RelevantSequenceOverride):
    """Part of a documentation chunk that describes an attribute."""

    doc_id: Optional[str] = None
    chunk_id: Optional[str] = None


# --- Attributes ---


class AttributeOverride(StrictRequestModel):
    """Attribute of a REST, SCIM or SQL object class. The key in the attribute map is its name."""

    name: Optional[str] = Field(default=None, description="Optional copy of the key in the attribute map.")
    description: Optional[str] = None
    type: Optional[str] = None
    format: Optional[str] = None
    mandatory: Optional[bool] = None
    updatable: Optional[bool] = None
    creatable: Optional[bool] = None
    readable: Optional[bool] = None
    multivalue: Optional[bool] = None
    returned_by_default: Optional[bool] = None
    relevant_documentations: Optional[List[RelevantDocumentationOverride]] = None
    relevant_sequences: Optional[List[AttributeSequenceOverride]] = Field(
        default=None,
        validation_alias=AliasChoices("relevant_sequences", "relevantSequences"),
        serialization_alias="relevant_sequences",
    )

    scim_attribute: Optional[str] = Field(default=None, description="Source SCIM attribute or path.")

    database_catalog: Optional[str] = Field(default=None, min_length=1)
    database_schema: Optional[str] = Field(default=None, min_length=1)
    table: Optional[str] = Field(default=None, min_length=1, description="Physical table of a SQL attribute.")
    column: Optional[str] = Field(default=None, min_length=1, description="Physical column of a SQL attribute.")
    primary_key: Optional[bool] = None
    foreign_key: Optional[SqlForeignKey] = None
    database_type: Optional[str] = Field(default=None, min_length=1)
    nullable: Optional[bool] = None
    unique: Optional[bool] = None
    generated: Optional[bool] = None
    default_value: Any = None


class AttributesOverride(StrictRequestModel):
    """Attributes in the shape of the GET result."""

    attributes: Dict[str, AttributeOverride]
    scim_context: Optional[Dict[str, Any]] = None
    sql_context: Optional[SqlContext] = None


class AttributeMapOverride(BaseModel):
    """Attributes as a direct map. Every key except the two contexts is an attribute name."""

    model_config = ConfigDict(extra="allow")
    __pydantic_extra__: Dict[str, AttributeOverride]

    scimContext: Optional[Dict[str, Any]] = None
    sqlContext: Optional[SqlContext] = None


def _attributes_shape(value: Any) -> str:
    if isinstance(value, AttributesOverride) or (isinstance(value, dict) and "attributes" in value):
        return "result"
    return "map"


AttributesOverrideBody = Annotated[
    Union[Annotated[AttributesOverride, Tag("result")], Annotated[AttributeMapOverride, Tag("map")]],
    Discriminator(_attributes_shape),
]


# --- Endpoints ---

_ENDPOINT_METHODS = (*EndpointMethod, "HEAD")


def _known_endpoint_method(value: str) -> str:
    if value.strip().upper() not in _ENDPOINT_METHODS:
        raise ValueError(f"method must be one of: {', '.join(_ENDPOINT_METHODS)}")
    return value


class EndpointParameterOverride(StrictRequestModel, EndpointRequestParameter):
    """Structured parameter of an endpoint."""


class EndpointOverride(StrictRequestModel):
    """Endpoint of an object class. ``path`` and ``method`` are mandatory, but midPoint can send them as null."""

    path: Optional[str]
    method: Optional[Annotated[str, AfterValidator(_known_endpoint_method)]] = Field(
        ..., description=f"HTTP method in any case: {', '.join(_ENDPOINT_METHODS)}."
    )
    description: Optional[str] = None
    response_content_type: Optional[str] = None
    request_content_type: Optional[str] = None
    suggested_use: Optional[List[EndpointSuggestedUse]] = None
    parameters: Optional[List[EndpointParameterOverride]] = None
    relevant_documentations: Optional[List[RelevantDocumentationOverride]] = None


class ScimSupportedFeatureOverride(StrictRequestModel, ScimSupportedFeature):
    pass


class ScimBulkFeatureOverride(StrictRequestModel, ScimBulkFeature):
    pass


class ScimFilterFeatureOverride(StrictRequestModel, ScimFilterFeature):
    pass


class ScimAuthenticationSchemeOverride(StrictRequestModel, ScimAuthenticationScheme):
    pass


class ScimServiceProviderMetaOverride(StrictRequestModel, ScimServiceProviderMeta):
    pass


class ScimCapabilitiesOverride(StrictRequestModel, ScimServiceProviderConfig):
    """SCIM service-provider capabilities as returned with the endpoints."""

    patch: ScimSupportedFeatureOverride
    bulk: ScimBulkFeatureOverride
    filter: ScimFilterFeatureOverride
    change_password: ScimSupportedFeatureOverride
    sort: ScimSupportedFeatureOverride
    etag: ScimSupportedFeatureOverride
    authentication_schemes: List[ScimAuthenticationSchemeOverride] = Field(default_factory=list)  # type: ignore[assignment]
    meta: Optional[ScimServiceProviderMetaOverride] = None


class EndpointsOverride(StrictRequestModel):
    endpoints: List[EndpointOverride]
    scim_capabilities: Optional[ScimCapabilitiesOverride] = None


class ConnectivityEndpointOverride(StrictRequestModel, ExtractedConnectivityEndpointInfo):
    """Endpoint for the connectivity test."""

    relevant_documentations: List[RelevantDocumentationOverride] = Field(default_factory=list)


class ConnectivityEndpointsOverride(StrictRequestModel):
    endpoints: List[ConnectivityEndpointOverride] = Field(
        ..., description="Endpoints for the connectivity test, most suitable first."
    )


# --- Object classes ---


class ObjectClassDetailOverride(StrictRequestModel):
    """One object class in the shape of the GET result. The name in the path is the one that is stored."""

    name: Optional[str] = None
    description: Optional[str] = None
    superclass: Optional[str] = None
    abstract: Optional[bool] = None
    embedded: Optional[bool] = None
    relevant: Optional[RelevantLevel] = Field(default=None, description="Text 'true', 'false' or 'maybe'.")
    confidence: Optional[ConfidenceLevel] = None
    relevant_documentations: Optional[List[RelevantDocumentationOverride]] = None
    attributes: Optional[Dict[str, AttributeOverride]] = None
    endpoints: Optional[List[EndpointOverride]] = None
    scim_context: Optional[Dict[str, Any]] = None
    sql_context: Optional[SqlContext] = None


class ObjectClassDetailResponse(ObjectClassDetailOverride):
    """
    One object class with its attributes and endpoints, in the shape of the PUT body.

    The PUT accepts this detail as its body, so a change of the PUT body changes this response too.
    """


class ObjectClassOverride(ObjectClassDetailOverride):
    name: str = Field(..., min_length=1)


class ObjectClassesOverride(StrictRequestModel):
    object_classes: List[ObjectClassOverride]


# --- Relations ---


class RelationOverride(StrictRequestModel, RelationRecord):
    """Relation between two object classes."""


class RelationsOverride(StrictRequestModel):
    relations: List[RelationOverride]


# --- Metadata ---


class BaseApiEndpointOverride(StrictRequestModel):
    uri: str = Field(..., description="Base URL or URI template of the API.")
    type: EndpointType = Field(
        default=EndpointType.UNKNOWN,
        description="'constant' if same for all deployments, 'dynamic' if not, empty when unknown.",
    )
    api_type: ApiType | None = Field(
        default=None, exclude=True, deprecated=True, description="Accepted and ignored. The block gives the protocol."
    )


class AvailabilityOverride(StrictRequestModel):
    """REST or SCIM connectivity info."""

    base_api_endpoint: List[BaseApiEndpointOverride] = Field(default_factory=list)
    status: ProtocolAvailability = ProtocolAvailability.UNKNOWN
    required_plan: str = ""
    sources: List[DetectionSource] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class SqlAvailabilityOverride(StrictRequestModel, SqlAvailabilityInfo):
    """SQL connectivity info."""


class InfoMetadataOverride(StrictRequestModel, InfoMetadataBase):
    """Application and API metadata."""

    api_type: List[ApiType] = Field(
        default_factory=list, description=f"API types in any case: {', '.join(API_TYPE_ALIASES)}."
    )
    rest_availability: AvailabilityOverride = Field(default_factory=AvailabilityOverride)
    scim_availability: AvailabilityOverride = Field(default_factory=AvailabilityOverride)
    sql_availability: SqlAvailabilityOverride = Field(default_factory=SqlAvailabilityOverride)

    @field_validator("api_type", mode="before")
    @classmethod
    def _normalize_api_type(cls, value: Any) -> Any:
        """Canonicalize the known names and leave unknown ones to the enum validation.

        midPoint sends its integration type here, which can be ``dummy``. It means no API type.
        """
        if not isinstance(value, list):
            return value
        names = [item.strip().lower() if isinstance(item, str) else item for item in value]
        known = [API_TYPE_ALIASES.get(name, name) if isinstance(name, str) else name for name in names]
        return [name for index, name in enumerate(known) if name != "dummy" and name not in known[:index]]


class InfoOverride(StrictRequestModel):
    info_metadata: Optional[InfoMetadataOverride] = Field(
        ..., description="Application and API metadata. Null removes the stored metadata."
    )
