import unittest

from app.tools.builtin.calculator import CALCULATOR
from app.tools.executor import ToolExecutor
from app.tools.registry import ToolRegistry


class ToolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.executor = ToolExecutor(ToolRegistry([CALCULATOR]))

    async def test_real_calculation(self):
        result = await self.executor.execute(
            "calculate", '{"operation":"multiply","a":128,"b":37}'
        )
        self.assertEqual(result, {"ok": True, "result": 4736})

    async def test_invalid_arguments(self):
        for arguments in [
            '{',
            '{"operation":"power","a":2,"b":3}',
            '{"operation":"add","a":1,"b":2,"extra":1}',
            '{"operation":"add","a":NaN,"b":2}',
        ]:
            with self.subTest(arguments=arguments):
                result = await self.executor.execute("calculate", arguments)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error"]["code"], "INVALID_ARGUMENTS")

    async def test_division_by_zero(self):
        result = await self.executor.execute(
            "calculate", '{"operation":"divide","a":1,"b":0}'
        )
        self.assertEqual(result["error"]["code"], "DIVISION_BY_ZERO")

    async def test_validation_feedback_identifies_field_without_echoing_input(self):
        result = await self.executor.execute("calculate", '{"operation":"invalid-private-value","a":1,"b":2}')
        self.assertEqual(result["error"]["fields"][0]["path"], "operation")
        self.assertNotIn("invalid-private-value", str(result))

    async def test_unknown_tool(self):
        result = await self.executor.execute("unregistered", '{}')
        self.assertEqual(result["error"]["code"], "UNKNOWN_TOOL")

    async def test_duplicate_registration_rejected(self):
        with self.assertRaises(ValueError):
            ToolRegistry([CALCULATOR, CALCULATOR])

    async def test_registry_instances_are_isolated(self):
        empty = ToolRegistry([])
        self.assertEqual(empty.definitions(), [])
        self.assertIsNone(empty.get("calculate"))
        self.assertIsNotNone(self.executor.registry.get("calculate"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
