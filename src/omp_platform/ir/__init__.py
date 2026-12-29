"""CaseGraph v4 public offline API."""
from .schema import (
    AcceptanceSpec, BoundaryDefaultsSpec, BoundarySpec, BoundaryTemplate, CaseGraphSpec,
    ExecutionSpec, FigureSpec, MaterialSpec, NamedExpressionRef, NamedExpressionSpec,
    NativeSettingOp, ProfileFileRef, PropertyLaw, QuantitySpec, ReferenceValuesSpec,
    ResourceBudgetSpec, SinusoidalLawSpec, SourceSpec, SourceTermSpec, StrictModel,
    UdfRef, UdfSourceSpec,
)
from .mesh_intent import MeshIntentSpec
from .observations import ObservationSpec
from .physics_modules import (
    PHYSICS_REGISTRY, DpmSpec, FlowSpec, MultiphaseSpec, PhysicsModule, PhysicsModuleRegistry,
    PhysicsModulesSpec, SpeciesSpec, ThermalSpec,
)
from .topology import (
    EntityGroupSpec, InterfaceSpec, MotionSpec, PeriodicPairSpec, PorousSpec, RegionSpec,
    TopologySpec, periodic_shadow_name,
)
from .tier2_guard import TIER1_OWNED_PATH_REGISTRY, guard_tier2_path
from .precheck import PrecheckResult, precheck_case_graph
from .compiler import compile_case_graph
