"""Self-check for the shape check: python -I tests/test_shape.py"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import shape  # noqa: E402

CONFIG = {"roots": ["Assets/Scripts"], "max_depth": 3, "folder_names": ["Parts", "UI", "Types", "Network"]}
ROOT = "Assets/Scripts/"


def rules(files, added, declared=None, allow=None, before=None, config=CONFIG):
    """files = {path under the root: source}. Returns the violated (rule, target) pairs and the allowed (rule, target) pairs."""
    files = {ROOT + path: text for path, text in files.items()}
    violations, allowed = shape.check(files, {ROOT + p: t for p, t in (before or {}).items()}, {ROOT + path for path in added},
                                      None if declared is None else [ROOT + path for path in declared], allow or {}, config)
    return sorted((rule, subject) for rule, subject, _ in violations), sorted((rule, subject) for rule, subject, _ in allowed)


def wrap(body):
    return "namespace Demo\n{\n" + body + "\n}\n"


USER_A = wrap("public sealed class Lamp { Mode mode; }")
USER_B = wrap("public sealed class Gauge { Mode mode; }")


class ParsingTests(unittest.TestCase):
    def test_declarations_carry_kind_bases_and_whether_they_are_top_level(self):
        found = shape.parse("a.cs", wrap("""
    public delegate void Changed(int value);
    public sealed class Foo : FooBase, IThing
    {
        private enum Inner { X }
        // class NotReal { }
        string text = "class AlsoNotReal { }";
    }"""))
        self.assertEqual([(t["kind"], t["name"], t["top"]) for t in found],
                         [("delegate", "Changed", True), ("class", "Foo", True), ("enum", "Inner", False)])
        self.assertEqual(found[1]["bases"], ["FooBase", "IThing"])

    def test_file_scoped_namespace_and_no_namespace_are_top_level_too(self):
        self.assertTrue(shape.parse("a.cs", "namespace Demo;\npublic enum Mode { A }\n")[0]["top"])
        self.assertTrue(shape.parse("a.cs", "public struct Size { public int W; }\n")[0]["top"])


class FileRuleTests(unittest.TestCase):
    def test_file_for_a_single_small_type_is_refused(self):
        files = {"Parts/Mode.cs": wrap("public enum Mode { A, B }"), "Parts/Lamp.cs": USER_A, "Parts/Gauge.cs": USER_B}
        self.assertIn(("single-type file", ROOT + "Parts/Mode.cs"), rules(files, ["Parts/Mode.cs"])[0])

    def test_shared_small_types_gathered_in_one_types_file_pass(self):
        files = {"Types/PartTypes.cs": wrap("public enum Mode { A }\n    public struct Size { public int W; }"),
                 "Parts/Lamp.cs": USER_A + "// Size", "Parts/Gauge.cs": USER_B.replace("Mode mode;", "Mode mode; Size size;"),
                 "Parts/Dial.cs": wrap("public sealed class Dial { Size size; }")}
        self.assertEqual(rules(files, ["Types/PartTypes.cs"])[0], [])

    def test_small_type_used_by_one_class_belongs_in_that_class_file(self):
        files = {"Types/PartTypes.cs": wrap("public enum Mode { A }\n    public enum Other { B }"),
                 "Parts/Lamp.cs": USER_A, "Parts/Gauge.cs": wrap("public sealed class Gauge { Other o; }"),
                 "Parts/Dial.cs": wrap("public sealed class Dial { Other o; }")}
        self.assertEqual(rules(files, ["Types/PartTypes.cs"])[0], [("single-use type", "Mode")])
        beside_its_user = {"Parts/Lamp.cs": wrap("public enum Mode { A }\n    public sealed class Lamp { Mode mode; }")}
        self.assertEqual(rules(beside_its_user, ["Parts/Lamp.cs"])[0], [])

    def test_new_code_file_must_be_declared_by_the_design(self):
        files = {"Parts/Lamp.cs": wrap("public sealed class Lamp { }")}
        self.assertEqual(rules(files, ["Parts/Lamp.cs"], declared=["Parts/Gauge.cs"])[0], [("new file", ROOT + "Parts/Lamp.cs")])
        self.assertEqual(rules(files, ["Parts/Lamp.cs"], declared=["Parts/Lamp.cs"])[0], [])
        self.assertEqual(rules(files, ["Parts/Lamp.cs"])[0], [], "A slice with no contract is not checked")

    def test_folder_depth_and_names_are_limited(self):
        files = {"UI/Parts/Types/Network/Deep.cs": wrap("public sealed class Deep { }"), "Stuff/Odd.cs": wrap("public sealed class Odd { }")}
        found = rules(files, list(files))[0]
        self.assertIn(("folder depth", ROOT + "UI/Parts/Types/Network/Deep.cs"), found)
        self.assertIn(("folder name", "Stuff"), found)

    def test_only_what_the_slice_added_is_judged(self):
        old = wrap("public enum Mode { A }")
        files = {"Parts/Mode.cs": old, "Parts/Lamp.cs": USER_A, "Parts/Open.cs": wrap("public class Open { }")}
        self.assertEqual(rules(files, [])[0], [])
        grown = wrap("public class Open { }\n    public class Fresh { }")
        self.assertEqual(rules({**files, "Parts/Open.cs": grown}, [], before={"Parts/Open.cs": files["Parts/Open.cs"]})[0],
                         [("unsealed class", "Fresh")], "In a changed file, only newly created types are checked")


class AbstractionRuleTests(unittest.TestCase):
    def test_interface_needs_two_implementations_unless_the_slice_gives_a_reason(self):
        files = {"Network/ILink.cs": wrap("public interface ILink { void Send(); }"),
                 "Network/Link.cs": wrap("public sealed class Link : ILink { public void Send() { } }")}
        self.assertEqual(rules(files, list(files))[0], [("interface", "ILink")])
        allowed = rules(files, list(files), allow={"ILink": "external boundary: network"})
        self.assertEqual(allowed, ([], [("interface", "ILink")]))
        two = {**files, "Network/FakeLink.cs": wrap("public sealed class FakeLink : ILink { public void Send() { } }")}
        self.assertEqual(rules(two, list(two))[0], [])

    def test_base_class_needs_two_children_and_a_base_name(self):
        base = wrap("public abstract class Part { public abstract void Draw(); }")
        child = wrap("public sealed class Lamp : Part { public override void Draw() { } }")
        found = rules({"Parts/Part.cs": base, "Parts/Lamp.cs": child}, ["Parts/Part.cs", "Parts/Lamp.cs"])[0]
        self.assertEqual(found, [("base class", "Part"), ("base name", "Part")])
        good = {"Parts/PartBase.cs": base.replace("class Part", "class PartBase"), "Parts/Lamp.cs": child.replace(": Part", ": PartBase"),
                "Parts/Gauge.cs": child.replace("Lamp : Part", "Gauge : PartBase")}
        self.assertEqual(rules(good, list(good))[0], [])

    def test_inheritance_deeper_than_the_limit_is_refused(self):
        files = {"Parts/ABase.cs": wrap("public abstract class ABase { }"), "Parts/A2.cs": wrap("public sealed class A2 : ABase { }"),
                 "Parts/B.cs": wrap("public class B : ABase { }"), "Parts/B2.cs": wrap("public sealed class B2 : B { }"),
                 "Parts/C.cs": wrap("public class C : B { }"), "Parts/C2.cs": wrap("public sealed class C2 : C { }"),
                 "Parts/D.cs": wrap("public sealed class D : C { }")}
        self.assertEqual([found for found in rules(files, list(files))[0] if found[0] == "inheritance depth"], [("inheritance depth", "C2"), ("inheritance depth", "D")])

    def test_extension_points_nobody_uses_and_unsealed_leaf_classes_are_refused(self):
        files = {"Parts/Lamp.cs": wrap("public class Lamp { protected virtual void OnLit() { } }")}
        self.assertEqual(rules(files, list(files))[0], [("unsealed class", "Lamp"), ("unused extension point", "Lamp.OnLit")])


class UnityInheritanceTests(unittest.TestCase):
    BASE = "public abstract class ScreenBase : MonoBehaviour { [SerializeField] private int order; %s }"

    def files(self, base_awake, child_body):
        child = "public sealed class %s : ScreenBase { " + child_body + " }"
        return {"UI/ScreenBase.cs": wrap(self.BASE % base_awake), "UI/Home.cs": wrap(child % "Home"), "UI/Menu.cs": wrap(child % "Menu")}

    def test_message_declared_in_base_and_child_must_chain_through_base(self):
        hidden = self.files("private void Awake() { }", "private void Awake() { }")
        self.assertEqual(rules(hidden, list(hidden))[0], [("hidden Unity message", "Home.Awake"), ("hidden Unity message", "Menu.Awake")])
        chained = self.files("protected virtual void Awake() { }", "protected override void Awake() { base.Awake(); }")
        self.assertEqual(rules(chained, list(chained))[0], [])
        forgot = self.files("protected virtual void Awake() { }", "protected override void Awake() { }")
        self.assertEqual(len(rules(forgot, list(forgot))[0]), 2, "If base is not called, the base's version does not run")

    def test_child_must_not_reuse_a_serialized_field_name_of_its_base(self):
        files = self.files("", "[SerializeField] private int order;")
        self.assertEqual(rules(files, list(files))[0], [("serialized field name clash", "Home.order"), ("serialized field name clash", "Menu.order")])

    def test_field_typed_as_a_plain_base_class_needs_serialize_reference(self):
        shapes = {"Parts/ShapeBase.cs": wrap("[System.Serializable] public abstract class ShapeBase { }"),
                  "Parts/Circle.cs": wrap("public sealed class Circle : ShapeBase { }"), "Parts/Box.cs": wrap("public sealed class Box : ShapeBase { }")}
        holder = "public sealed class Holder : MonoBehaviour { [%s] private ShapeBase shape; [SerializeField] private List<ShapeBase> more; }"
        files = {**shapes, "Parts/Holder.cs": wrap(holder % "SerializeField")}
        self.assertEqual(rules(files, list(files))[0], [("polymorphic serialization", "Holder.more"), ("polymorphic serialization", "Holder.shape")])
        fixed = {**shapes, "Parts/Holder.cs": wrap(holder.replace("[SerializeField] private List", "[SerializeReference] private List") % "SerializeReference")}
        self.assertEqual(rules(fixed, list(fixed))[0], [])


class AuditTests(unittest.TestCase):
    def test_audit_judges_the_whole_project_and_groups_by_rule_with_the_most_frequent_first(self):
        files = {ROOT + "Parts/Mode.cs": wrap("public enum Mode { A }"), ROOT + "Parts/Lamp.cs": wrap("public class Lamp { Mode mode; }"),
                 ROOT + "Parts/Gauge.cs": wrap("public class Gauge { Mode mode; }")}
        found = shape.audit(files, CONFIG)
        self.assertEqual([(rule, len(items)) for rule, items in found.items()], [("unsealed class", 2), ("single-type file", 1)])
        self.assertEqual(found["single-type file"][0][0], ROOT + "Parts/Mode.cs")


class ReportTests(unittest.TestCase):
    def test_measure_counts_files_types_small_files_and_folders(self):
        numbers = shape.measure({"Assets/Scripts/Parts/Lamp.cs": USER_A, "Assets/Scripts/Types/T.cs": wrap("public enum Mode { A }\n    public struct S { }")})
        self.assertEqual((numbers["files"], numbers["small"]), (2, 2))
        self.assertEqual(numbers["types"], {"class": 1, "enum": 1, "struct": 1})
        self.assertEqual(numbers["folders"], ["Assets/Scripts/Parts", "Assets/Scripts/Types"])


if __name__ == "__main__":
    unittest.main()
