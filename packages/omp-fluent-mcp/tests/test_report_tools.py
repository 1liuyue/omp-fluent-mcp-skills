import unittest
from types import SimpleNamespace
from pyfluent_mcp_compat.tools import surface_integral_tool, flux_balance_tool, companion_domain_tools


def _vertex_result():
 return SimpleNamespace(status='ok',stdout='''Average of Surface Vertex Values\n Y Velocity [m/s]\n m01 17.058174\n u1_s_000 14.729071\n Net 15.8936225\n''',stderr='',error_code=None)


class FakeBackend:
 def is_connected(self): return True
 async def get_active_status(self,paths):
  return {'results':{p:True for p in paths}}
 async def get_command_arguments(self,path):
  return {'argument_names':['surface_names'],'arguments':{'surface_names':{'type_hint':'StringList','is_active':True,'allowed_values':['inlet','outlet','m01','u1_s_000']}}}
 async def get_allowed_values(self,paths):
  return {path: [] for path in paths}
 async def validate_code(self,code):
  return SimpleNamespace(status='ok',error_code=None,message=None,warnings=[])
 async def run_code(self,code):
  return SimpleNamespace(status='ok',stdout='''Area-Weighted Average\n Static Pressure [Pa]\n inlet 429.11643\n''',stderr='',error_code=None)

class StructuredReportToolTests(unittest.IsolatedAsyncioTestCase):
 def setUp(self):
  self._original_run_code = FakeBackend.run_code

 def tearDown(self):
  FakeBackend.run_code = self._original_run_code

 async def test_surface_integral_tool_returns_value_and_units(self):
  result=await surface_integral_tool(FakeBackend(),operation='area_weighted_avg',field='pressure',surfaces=['inlet'],domain='mixture')
  self.assertEqual(result['status'],'ok');self.assertEqual(result['units'],'Pa');self.assertEqual(result['values'][0]['value'],429.11643)
 async def test_vertex_avg_returns_point_and_rake_values_with_definition(self):
  backend=FakeBackend()
  async def vertex_run(code):
   return _vertex_result()
  backend.run_code=vertex_run
  result=await surface_integral_tool(backend,operation='vertex_avg',field='y-velocity',surfaces=['m01','u1_s_000'],domain='mixture')
  self.assertEqual(result['status'],'ok')
  self.assertEqual(result['units'],'m/s')
  self.assertEqual(result['weighting'],'vertex-average')
  self.assertEqual([row['surface'] for row in result['values']],['m01','u1_s_000'])
  self.assertEqual(result['values'][0]['value'],17.058174)

 async def test_vertex_avg_rejects_non_finite_output(self):
  backend=FakeBackend()
  async def non_finite_run(code):
   return SimpleNamespace(status='ok',stdout='Average of Surface Vertex Values\n Y Velocity [m/s]\n m01 NaN\n',stderr='',error_code=None)
  backend.run_code=non_finite_run
  result=await surface_integral_tool(backend,operation='vertex_avg',field='y-velocity',surfaces=['m01'],domain='mixture')
  self.assertEqual(result['error_code'],'result_not_finite')

 async def test_vertex_avg_rejects_missing_units(self):
  backend=FakeBackend()
  async def no_units_run(code):
   return SimpleNamespace(status='ok',stdout='Average of Surface Vertex Values\n m01 1.0\n',stderr='',error_code=None)
  backend.run_code=no_units_run
  result=await surface_integral_tool(backend,operation='vertex_avg',field='y-velocity',surfaces=['m01'],domain='mixture')
  self.assertEqual(result['error_code'],'result_incomplete')

 async def test_flux_balance_tool_requires_a_declared_denominator_for_a_ratio(self):
  undeclared=await flux_balance_tool(FakeBackend(),surface_flows={'inlet':-10,'outlet':9.9})
  self.assertIsNone(undeclared['relative_imbalance'])
  result=await flux_balance_tool(FakeBackend(),surface_flows={'inlet':-10,'outlet':9.9},denominator='smallest-boundary')
  self.assertAlmostEqual(result['relative_imbalance'],0.1/9.9)
 def test_tools_are_registered(self):
  names={x.spec.name for x in companion_domain_tools()};self.assertIn('compute_surface_integral',names);self.assertIn('compute_flux_balance',names);self.assertIn('compute_boundary_flux',names)
