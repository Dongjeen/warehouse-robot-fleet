from app.setup.geometry import is_simple_polygon, point_in_polygon, polygons_overlap, rect_points

SQUARE = rect_points([0, 0, 4, 4])


def test_point_in_polygon():
    assert point_in_polygon((2, 2), SQUARE)
    assert not point_in_polygon((5, 2), SQUARE)
    assert not point_in_polygon((4, 2), SQUARE)  # on the edge counts as outside


def test_rects_that_only_touch_do_not_overlap():
    assert not polygons_overlap(SQUARE, rect_points([4, 0, 2, 2]))


def test_overlapping_and_contained_rects():
    assert polygons_overlap(SQUARE, rect_points([3, 3, 2, 2]))
    assert polygons_overlap(SQUARE, rect_points([1, 1, 1, 1]))  # fully inside
    assert polygons_overlap(SQUARE, rect_points([0, 0, 4, 4]))  # identical


def test_triangle_against_rect():
    tri = [(5, 0), (8, 0), (6, 3)]
    assert not polygons_overlap(SQUARE, tri)
    assert polygons_overlap(rect_points([5.5, 0.5, 1, 1]), tri)


def test_cross_shaped_overlap_without_vertices_inside():
    # a long thin rect crossing the square: no corner of either lies inside the other
    assert polygons_overlap(SQUARE, rect_points([-1, 1.5, 6, 1]))


def test_simple_polygon():
    assert is_simple_polygon([(0, 0), (4, 0), (4, 4)])
    assert not is_simple_polygon([(0, 0), (4, 4), (4, 0), (0, 4)])  # bow tie
    assert not is_simple_polygon([(0, 0), (1, 1), (2, 2)])  # no area
