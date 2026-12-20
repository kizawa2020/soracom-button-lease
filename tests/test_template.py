"""template.yaml の整合性(PyYAML が無い環境ではスキップ)。

`aws cloudformation package` は Globals の CodeUri を処理しないため、CodeUri は各関数に書く。
書き漏れると、プロジェクト全体がzipされ、Lambdaが handlers を読み込めずに失敗する。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


def load_template():
    class Loader(yaml.SafeLoader):
        pass

    Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    with open(os.path.join(ROOT, "template.yaml"), encoding="utf-8") as f:
        return yaml.load(f, Loader=Loader)


@unittest.skipIf(yaml is None, "PyYAML がありません")
class TemplateTests(unittest.TestCase):
    def functions(self):
        resources = load_template()["Resources"]
        return {k: v["Properties"] for k, v in resources.items()
                if v["Type"] == "AWS::Serverless::Function"}

    def test_every_function_has_its_own_code_uri(self):
        for name, props in self.functions().items():
            self.assertEqual(props.get("CodeUri"), "src/", name)

    def test_globals_do_not_rely_on_code_uri(self):
        glob = load_template().get("Globals", {}).get("Function", {})
        self.assertNotIn("CodeUri", glob)

    def test_api_does_not_invoke_lambda_with_caller_credentials(self):
        """呼び出し元の権限でLambdaを呼ぶと、エージェントに lambda:InvokeFunction が必要になる。"""
        api = load_template()["Resources"]["LeaseApi"]["Properties"]["Auth"]
        self.assertEqual(api.get("DefaultAuthorizer"), "AWS_IAM")
        self.assertEqual(api.get("InvokeRole"), "NONE")

    def test_every_handler_exists_in_handlers_module(self):
        import handlers
        for name, props in self.functions().items():
            module, func = props["Handler"].split(".")
            self.assertEqual(module, "handlers", name)
            self.assertTrue(callable(getattr(handlers, func, None)), f"{name}: {func}")


if __name__ == "__main__":
    unittest.main()
