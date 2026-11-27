# -*- coding: utf-8 -*-
"""Tests of the geometry core (reshape_core.py). No QGIS needed:

    python -m unittest discover -s tests        (from the plugin folder)
"""

import importlib.util
import os
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "reshape_core", os.path.join(os.path.dirname(_HERE), "reshape_core.py"))
core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(core)

EPS = 0.001


def square(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def poly(key, ring, editable=True):
    return core.Item(key, "poly", [[ring]], editable)


def line(key, pts, editable=True):
    return core.Item(key, "line", [[pts]], editable)


def area(item_parts):
    return core.polygon_area(item_parts[0][0])


def has_pt(pts, p, eps=1e-6):
    return any(core.dist(q, p) <= eps for q in pts)


class PathHelpers(unittest.TestCase):

    def test_sub_and_point_at(self):
        p = core.Path([(0, 0), (10, 0), (10, 10)])
        self.assertEqual(p.length, 20)
        self.assertEqual(p.point_at(15), (10, 5))
        self.assertEqual(p.sub(5, 15), [(5, 0), (10, 0), (10, 5)])
        self.assertEqual(p.sub(15, 5), [(10, 5), (10, 0), (5, 0)])

    def test_contacts_sorted_along_sketch(self):
        sk = core.Path([(2, -1), (2, 11)])
        cs = core.contacts(sk, square(0, 0, 10, 10), True, EPS)
        self.assertEqual(len(cs), 2)
        self.assertEqual(cs[0].pt, (2, 0))
        self.assertEqual(cs[1].pt, (2, 10))

    def test_touch_within_eps(self):
        sk = core.Path([(2, 10.0004), (2, 15)])
        cs = core.contacts(sk, square(0, 0, 10, 10), True, EPS)
        self.assertEqual(len(cs), 1)
        self.assertEqual(cs[0].pt, (2, 10))


class SingleFeature(unittest.TestCase):

    def test_polygon_grows_outside(self):
        sk = core.Path([(2, 9), (2, 12), (8, 12), (8, 9)])
        opts, reason = core.reshape_feature("poly", [[square(0, 0, 10, 10)]], sk, EPS)
        self.assertIsNone(reason)
        self.assertEqual(opts[0].kind, "grow")
        self.assertAlmostEqual(area(opts[0].new_parts), 112.0)
        self.assertEqual(len(opts), 2)          # the alternative: only the bulge
        self.assertAlmostEqual(area(opts[1].new_parts), 12.0)

    def test_polygon_cut_keeps_greatest_perimeter(self):
        sk = core.Path([(2, 11), (2, 8), (8, 8), (8, 11)])
        opts, _r = core.reshape_feature("poly", [[square(0, 0, 10, 10)]], sk, EPS)
        self.assertEqual(opts[0].kind, "cut")
        self.assertAlmostEqual(area(opts[0].new_parts), 88.0)
        self.assertAlmostEqual(area(opts[1].new_parts), 12.0)

    def test_orientation_kept(self):
        ring = list(reversed(square(0, 0, 10, 10)))     # clockwise
        sk = core.Path([(2, 9), (2, 12), (8, 12), (8, 9)])
        opts, _r = core.reshape_feature("poly", [[ring]], sk, EPS)
        self.assertLess(core.signed_area(opts[0].new_parts[0][0]), 0)

    def test_polygon_touched_once(self):
        sk = core.Path([(2, 5), (2, 15)])
        opts, reason = core.reshape_feature("poly", [[square(0, 0, 10, 10)]], sk, EPS)
        self.assertEqual(opts, [])
        self.assertIn("twice", reason)

    def test_line_two_contacts(self):
        sk = core.Path([(2, -1), (2, 2), (6, 2), (6, -1)])
        opts, _r = core.reshape_feature("line", [[[(0, 0), (10, 0)]]], sk, EPS)
        self.assertEqual(opts[0].new_parts[0][0],
                         [(0, 0), (2, 0), (2, 2), (6, 2), (6, 0), (10, 0)])

    def test_line_two_contacts_reversed_sketch(self):
        sk = core.Path([(6, -1), (6, 2), (2, 2), (2, -1)])
        opts, _r = core.reshape_feature("line", [[[(0, 0), (10, 0)]]], sk, EPS)
        self.assertEqual(opts[0].new_parts[0][0],
                         [(0, 0), (2, 0), (2, 2), (6, 2), (6, 0), (10, 0)])

    def test_line_extend_from_end(self):
        sk = core.Path([(10, 0), (15, 3)])
        opts, _r = core.reshape_feature("line", [[[(0, 0), (10, 0)]]], sk, EPS)
        self.assertEqual(opts[0].kind, "single")
        self.assertEqual(opts[0].new_parts[0][0], [(0, 0), (10, 0), (15, 3)])

    def test_line_single_trims_shorter_side(self):
        sk = core.Path([(8, 0), (9, 4)])
        opts, _r = core.reshape_feature("line", [[[(0, 0), (10, 0)]]], sk, EPS)
        self.assertEqual(opts[0].new_parts[0][0], [(0, 0), (8, 0), (9, 4)])

    def test_line_single_off(self):
        sk = core.Path([(10, 0), (15, 3)])
        opts, reason = core.reshape_feature("line", [[[(0, 0), (10, 0)]]], sk, EPS,
                                            single=False)
        self.assertEqual(opts, [])
        self.assertIn("single", reason)


class Topological(unittest.TestCase):

    def test_shared_edge_moves_both(self):
        a = poly("A", square(0, 0, 10, 10))
        b = poly("B", list(reversed(square(10, 0, 20, 10))))
        sk = [(10, 2), (13, 4), (13, 6), (10, 8)]
        plan = core.topological_plan([a, b], sk, EPS, pull=True)
        self.assertTrue(plan.ok, plan.reason)
        self.assertEqual(plan.primary, "A")
        self.assertEqual(set(plan.changes), {"A", "B"})
        aa, ab = area(plan.changes["A"]), area(plan.changes["B"])
        self.assertGreater(aa, 100)
        self.assertAlmostEqual(aa + ab, 200.0)
        self.assertTrue(has_pt(plan.changes["B"][0][0], (13, 4)))

    def test_sketch_from_other_side(self):
        # the sketch starts inside B: B is cut and A grows the same way
        a = poly("A", square(0, 0, 10, 10))
        b = poly("B", square(10, 0, 20, 10))
        sk = [(11, 2), (10, 2), (13, 4), (13, 6), (10, 8), (11, 8)]
        plan = core.topological_plan([b, a], sk, EPS, pull=True)
        self.assertTrue(plan.ok, plan.reason)
        self.assertAlmostEqual(area(plan.changes["A"]) + area(plan.changes["B"]), 200.0)
        self.assertGreater(area(plan.changes["A"]), 100)

    def test_node_moves_to_new_edge(self):
        a = poly("A", square(0, 0, 10, 10))
        b = poly("B", square(10, 0, 20, 5))
        c = poly("C", square(10, 5, 20, 10))
        sk = [(10, 2), (12, 3), (12, 7), (10, 8)]
        plan = core.topological_plan([a, b, c], sk, EPS, pull=True)
        self.assertTrue(plan.ok, plan.reason)
        total = sum(area(plan.changes[k]) for k in "ABC")
        self.assertAlmostEqual(total, 200.0)
        self.assertTrue(has_pt(plan.changes["B"][0][0], (12, 5)))
        self.assertTrue(has_pt(plan.changes["C"][0][0], (12, 5)))
        self.assertFalse(has_pt(plan.changes["B"][0][0], (10, 5)))

    def test_coincident_line_and_stacked_layer(self):
        a = poly("A", square(0, 0, 10, 10))
        a2 = poly("A2", square(0, 0, 10, 10))           # same polygon, other layer
        l = line("L", [(10, -5), (10, 15)])             # line on the shared edge
        sk = [(10, 2), (13, 4), (13, 6), (10, 8)]
        plan = core.topological_plan([a, a2, l], sk, EPS)
        self.assertTrue(plan.ok, plan.reason)
        self.assertAlmostEqual(area(plan.changes["A2"]), area(plan.changes["A"]))
        self.assertEqual(plan.changes["L"][0][0],
                         [(10, -5), (10, 2), (13, 4), (13, 6), (10, 8), (10, 15)])

    def test_line_ending_on_edge_follows(self):
        a = poly("A", square(0, 0, 10, 10))
        l = line("L", [(20, 5), (10, 5)])               # ends on the edge
        sk = [(10, 2), (13, 4), (13, 6), (10, 8)]
        plan = core.topological_plan([a, l], sk, EPS, pull=True)
        self.assertEqual(plan.changes["L"][0][0], [(20, 5), (13, 5)])

    def test_not_shared_is_reported(self):
        a = poly("A", square(0, 0, 10, 10))
        far = poly("F", square(11, 3, 12, 7))           # crossed but not sharing
        sk = [(10, 2), (13, 4), (13, 6), (10, 8)]
        plan = core.topological_plan([a, far], sk, EPS)
        self.assertNotIn("F", plan.changes)
        self.assertIn("F", plan.crossed)

    def test_readonly_never_primary(self):
        a = poly("A", square(0, 0, 10, 10), editable=False)
        sk = [(10, 2), (13, 4), (13, 6), (10, 8)]
        plan = core.topological_plan([a], sk, EPS)
        self.assertFalse(plan.ok)

    def test_alternatives_cycle(self):
        a = poly("A", square(0, 0, 10, 10))
        sk = [(2, 9), (2, 12), (8, 12), (8, 9)]
        p0 = core.topological_plan([a], sk, EPS, alt=0)
        p1 = core.topological_plan([a], sk, EPS, alt=1)
        self.assertEqual(p0.options, 2)
        self.assertAlmostEqual(area(p0.changes["A"]), 112.0)
        self.assertAlmostEqual(area(p1.changes["A"]), 12.0)

    def test_extend_stacked_lines(self):
        l1 = line("L1", [(0, 0), (10, 0)])
        l2 = line("L2", [(0, 0), (10, 0)])
        plan = core.topological_plan([l1, l2], [(10, 0), (15, 3)], EPS)
        self.assertEqual(plan.changes["L2"][0][0], [(0, 0), (10, 0), (15, 3)])

    def test_neighbour_not_pulled_without_topological_editing(self):
        # A and its copy A2 (other layer) change; neighbour B keeps its shape
        a = poly("A", square(0, 0, 10, 10))
        a2 = poly("A2", list(reversed(square(0, 0, 10, 10))))
        b = poly("B", square(10, 0, 20, 10))
        l = line("L", [(10, -5), (10, 15)])
        a.selected = True                               # the cut would else go to B
        for sk, expect in (([(10, 2), (13, 4), (13, 6), (10, 8)], 112.0),           # grow
                           ([(11, 2), (10, 2), (7, 4), (7, 6), (10, 8), (11, 8)], 88.0)):  # cut
            plan = core.topological_plan([b, a, a2, l], sk, EPS)
            self.assertTrue(plan.ok, plan.reason)
            self.assertNotIn("B", plan.changes)
            self.assertIn("L", plan.changes)
            self.assertAlmostEqual(area(plan.changes["A"]), expect)
            self.assertAlmostEqual(area(plan.changes["A2"]), expect)

    def test_selected_then_active_layer_reshaped_first(self):
        # the line runs between A and B: A can grow or B can be cut
        sk = [(10, 2), (13, 4), (13, 6), (10, 8)]
        for flag, expect in (("selected", "B"), ("active", "B"), (None, "A")):
            a = poly("A", square(0, 0, 10, 10))
            b = poly("B", square(10, 0, 20, 10))
            if flag:
                setattr(b, flag, True)
            plan = core.topological_plan([a, b], sk, EPS)
            self.assertTrue(plan.ok, plan.reason)
            self.assertEqual(plan.primary, expect)
            self.assertEqual(set(plan.changes), {expect})

    def test_line_end_not_pulled_without_topological_editing(self):
        a = poly("A", square(0, 0, 10, 10))
        l = line("L", [(20, 5), (10, 5)])
        plan = core.topological_plan([a, l], [(10, 2), (13, 4), (13, 6), (10, 8)], EPS)
        self.assertNotIn("L", plan.changes)

    def test_independent_neighbour_not_pulled(self):
        # green A on top of its copy A2; big brown B below the shared edge
        a = poly("A", square(0, 0, 10, 10))
        a2 = poly("A2", square(0, 0, 10, 10))
        b = poly("B", square(-50, -50, 50, 0))
        for sk, expect in (([(2, 0), (2, 3), (8, 3), (8, 0)], 82.0),          # cut A
                           ([(2, 0), (2, -3), (8, -3), (8, 0)], 118.0)):      # grow A
            plan = core.independent_plan([b, a, a2], sk, EPS)
            self.assertTrue(plan.ok, plan.reason)
            self.assertEqual(set(plan.changes), {"A", "A2"})
            self.assertAlmostEqual(area(plan.changes["A"]), expect)
            self.assertAlmostEqual(area(plan.changes["A2"]), expect)
            # Tab: the other side (B) instead
            results = [set(core.independent_plan([b, a, a2], sk, EPS, alt=k).changes)
                       for k in range(plan.options)]
            self.assertIn({"B"}, results)
            # topological editing on: all of them
            plan = core.independent_plan([b, a, a2], sk, EPS, pull=True)
            self.assertEqual(set(plan.changes), {"A", "A2", "B"})

    def test_independent_overlapping(self):
        a = poly("A", square(0, 0, 10, 10))
        b = poly("B", square(1, 1, 9, 9))               # on top, not sharing
        sk = [(2, 8), (2, 12), (8, 12), (8, 8)]
        plan = core.independent_plan([a, b], sk, EPS)
        self.assertEqual(set(plan.changes), {"A", "B"})
        self.assertAlmostEqual(area(plan.changes["A"]), 112.0)
        self.assertAlmostEqual(area(plan.changes["B"]), 64.0 + 6 * 3)


if __name__ == "__main__":
    unittest.main()
