import unittest
from unittest.mock import patch

from pyfluent_mcp_compat.tool_search import search_api_tool


class SearchApiToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_parses_path_kind_and_similarity(self):
        hit = "<solver_session>.setup.models.viscous (Parameter) (similarity: 98.31%)"
        with patch("pyfluent_mcp_compat.tool_search._run_search", return_value=[hit]):
            result = await search_api_tool(None, query="viscous", mode="semantic")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["hits"][0]["path"], "setup.models.viscous")
        self.assertEqual(result["hits"][0]["kind"], "parameter")
        self.assertEqual(result["hits"][0]["similarity"], 98.31)
        self.assertEqual(result["mode_used"], "semantic")

    async def test_auto_falls_back_to_wildcard_when_nltk_missing(self):
        hit = "<solver_session>.setup.models.viscous (Object)"
        with patch(
            "pyfluent_mcp_compat.tool_search._run_search",
            side_effect=[ImportError("nltk missing"), [hit]],
        ) as search:
            result = await search_api_tool(None, query="viscous", mode="auto")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["mode_used"], "wildcard")
        self.assertIn("nltk missing", result["degraded_reason"])
        self.assertEqual(search.call_args_list[1].args[0], "*viscous*")

    async def test_semantic_mode_reports_install_hint(self):
        with patch(
            "pyfluent_mcp_compat.tool_search._run_search",
            side_effect=ImportError("nltk missing"),
        ):
            result = await search_api_tool(None, query="viscous", mode="semantic")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error_code"], "semantic_search_unavailable")
        self.assertIn("ansys-fluent-core[search]", result["install_hint"])

    async def test_top_k_bounds_returned_hits(self):
        hits = [f"<solver_session>.setup.item{i} (Parameter)" for i in range(20)]
        with patch("pyfluent_mcp_compat.tool_search._run_search", return_value=hits):
            result = await search_api_tool(None, query="item", mode="wildcard", top_k=3)
        self.assertEqual(result["total"], 20)
        self.assertEqual(result["returned"], 3)
        self.assertTrue(result["truncated"])

    async def test_empty_query_is_invalid(self):
        result = await search_api_tool(None, query="  ")
        self.assertEqual(result["error_code"], "invalid_arguments")


if __name__ == "__main__":
    unittest.main()
