import math

import numpy as np
import pytest
import useq
from pymmcore_plus import CMMCorePlus

from pymmcore_widgets.hcs._plate_calibration_widget import (
    PlateCalibrationWidget,
    fit_plate_pose,
)
from pymmcore_widgets.useq_widgets._well_plate_widget import DATA_POSITION


def test_plate_calibration_value(global_mmcore: CMMCorePlus, qtbot) -> None:
    wdg = PlateCalibrationWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    plan = useq.WellPlatePlan(plate="96-well", a1_center_xy=(10, 20), rotation=2)
    wdg.setValue(plan)
    assert wdg.value() == plan


def test_plate_calibration(global_mmcore: CMMCorePlus, qtbot) -> None:
    wdg = PlateCalibrationWidget(mmcore=global_mmcore)
    wdg.show()
    qtbot.addWidget(wdg)

    with qtbot.waitSignal(wdg.calibrationChanged) as sig:
        wdg.setValue(
            useq.WellPlatePlan(
                plate="24-well",
                a1_center_xy=(0, 0),
                rotation=2,
                selected_wells=slice(0, 8, 2),
            )
        )
    assert sig.args == [True]
    assert wdg.value().plate.rows == 4
    assert wdg._tab_wdg.isTabEnabled(1)
    assert wdg._tab_wdg.currentIndex() == 1
    assert not wdg._plate_test.selectedIndices()
    # the info text should not contain the warning about well spacing
    assert "Expected well spacing of" not in wdg._info.text()

    with qtbot.waitSignal(wdg.calibrationChanged) as sig:
        wdg.setValue("96-well")
    assert sig.args == [False]
    assert wdg.value()
    assert wdg.value().plate.rows == 8
    assert not wdg._tab_wdg.isTabEnabled(1)

    with qtbot.waitSignal(wdg.calibrationChanged) as sig:
        wdg.setValue(useq.WellPlate.from_str("12-well"))
    assert sig.args == [False]
    assert wdg.value().plate.rows == 3
    assert not wdg._tab_wdg.isTabEnabled(1)

    ORIGIN = (10, 20)
    # centers on the plate's nominal grid (rows go down in stage Y)
    dx, dy = (v * 1000 for v in wdg.value().plate.well_spacing)
    # first well
    wdg._plate_view.setSelectedIndices({(0, 0)})
    with qtbot.waitSignal(wdg.calibrationChanged) as sig:
        wdg._current_calibration_widget().setWellCenter(ORIGIN)
        assert sig.args == [False]
        assert not wdg._origin_spacing_rotation()
        assert not wdg._tab_wdg.isTabEnabled(1)

    # second well
    wdg._plate_view.setSelectedIndices({(0, 1)})
    with qtbot.waitSignal(wdg.calibrationChanged) as sig:
        wdg._current_calibration_widget().setWellCenter((ORIGIN[0] + dx, ORIGIN[1]))
        assert sig.args == [False]
        assert not wdg._origin_spacing_rotation()
        assert not wdg._tab_wdg.isTabEnabled(1)

    # third well (will now be calibrated)
    wdg._plate_view.setSelectedIndices({(1, 1)})
    with qtbot.waitSignal(wdg.calibrationChanged) as sig:
        wdg._current_calibration_widget().setWellCenter(
            (ORIGIN[0] + dx, ORIGIN[1] - dy)
        )
        assert sig.args == [True]
        assert wdg._tab_wdg.isTabEnabled(1)
    assert wdg._origin_spacing_rotation() is not None
    assert wdg.value().a1_center_xy == pytest.approx(ORIGIN)

    # clear third well, show that it becomes uncalibrated
    with qtbot.waitSignal(wdg.calibrationChanged) as sig:
        wdg._current_calibration_widget().setWellCenter(None)
        assert sig.args == [False]
        assert not wdg._tab_wdg.isTabEnabled(1)
    assert wdg._origin_spacing_rotation() is None


def test_plate_calibration_collinear(global_mmcore: CMMCorePlus, qtbot):
    wdg = PlateCalibrationWidget(mmcore=global_mmcore)
    wdg.show()
    qtbot.addWidget(wdg)
    wdg.setValue("24-well")

    spacing = 100
    for point in ((0, 0), (1, 1), (2, 2)):
        wdg._plate_view.setSelectedIndices({point})
        with qtbot.waitSignal(wdg.calibrationChanged):
            wdg._current_calibration_widget().setWellCenter(
                (point[0] * spacing, point[1] * spacing)
            )

    assert "Ensure points are not collinear" in wdg._info.text()
    wdg._plate_view.setSelectedIndices({(3, 2)})
    with qtbot.waitSignal(wdg.calibrationChanged):
        wdg._current_calibration_widget().setWellCenter((3 * spacing, 2 * spacing))

    assert "Ensure points are not collinear" not in wdg._info.text()


def test_plate_calibration_items(global_mmcore: CMMCorePlus, qtbot) -> None:
    wdg = PlateCalibrationWidget(mmcore=global_mmcore)
    wdg.show()
    qtbot.addWidget(wdg)

    scene = wdg._plate_view._scene
    scene_test = wdg._plate_test._scene

    # set the plan so that the plate is calibrated
    wdg.setValue(useq.WellPlatePlan(plate="96-well", a1_center_xy=(0, 0)))
    assert scene.items()
    # we should have 96 QGraphicsEllipseItem wells, each with a QGraphicsTextItem
    assert len(scene.items()) == 96 * 2

    assert scene_test.items()
    # we should have 96 QGraphicsEllipseItem wells, each with 5 HoverWellItem
    assert len(scene_test.items()) == 96 + (96 * 5)

    # we should not have any items in the test scene since not yet calibrated
    wdg.setValue("24-well")
    assert not scene_test.items()


def test_plate_calibration_well_test(global_mmcore: CMMCorePlus, qtbot) -> None:
    np.random.seed(42)

    wdg = PlateCalibrationWidget(mmcore=global_mmcore)
    wdg.show()
    qtbot.addWidget(wdg)

    # circular plate
    wdg.setValue("96-well")
    well_wdg = wdg._current_calibration_widget()
    well_wdg.setWellCenter((100, 100))

    assert global_mmcore.getXPosition() == 0
    assert global_mmcore.getYPosition() == 0

    global_mmcore.waitForSystem()
    wdg._move_to_test_position()

    global_mmcore.waitForSystem()
    x, y = global_mmcore.getXYPosition()
    cx, cy = well_wdg.wellCenter()
    w, h = wdg.value().plate.well_size
    r = w * 1000 / 2
    distance_squared = (x - cx) ** 2 + (y - cy) ** 2
    # assert that the current position is on the circumference of the well
    assert math.isclose(distance_squared, r**2, rel_tol=0.0001)

    # rectangular plate
    wdg.setValue("384-well")
    well_wdg = wdg._current_calibration_widget()
    well_wdg.setWellCenter((100, 100))

    global_mmcore.waitForSystem()
    wdg._move_to_test_position()

    global_mmcore.waitForSystem()
    x, y = global_mmcore.getXYPosition()
    cx, cy = well_wdg.wellCenter()
    w, h = wdg.value().plate.well_size
    w, h = w * 1000, h * 1000

    vertices = [
        (round(cx - w / 2), round(cy - h / 2)),  # top left
        (round(cx + w / 2), round(cy - h / 2)),  # top right
        (round(cx + w / 2), round(cy + h / 2)),  # bottom right
        (round(cx - w / 2), round(cy + h / 2)),  # bottom left
    ]
    # assert that the current position is one of the vertices
    assert (round(x), round(y)) in vertices


def test_plate_calibration_test_positions(global_mmcore: CMMCorePlus, qtbot) -> None:
    wdg = PlateCalibrationWidget(mmcore=global_mmcore)
    wdg.show()
    qtbot.addWidget(wdg)

    wdg.setValue(useq.WellPlatePlan(plate="96-well", a1_center_xy=(0, 0)))

    scene = wdg._plate_test._scene
    assert scene.items()

    hover_items = list(reversed(scene.items()))[96:101]
    expected_data = [
        (0, 0, "A1"),
        (-3200, 0, "A1"),
        (3200, 0, "A1"),
        (0, 3200, "A1"),
        (0, -3200, "A1"),
    ]
    data = []
    for hover_item in hover_items:
        hover_item_data = hover_item.data(DATA_POSITION)
        data.append((hover_item_data.x, hover_item_data.y, hover_item_data.name))

    assert data == expected_data


@pytest.mark.parametrize(
    ("rows", "cols", "calibrated_wells", "min_required", "expected"),
    [
        # 1x1 plate: single well calibration
        (1, 1, {(0, 0): (100.0, 200.0)}, 1, ((100.0, 200.0), (10, 10), 0.0)),
        # 1x2 plate: single row, two wells
        (
            1,
            2,
            {(0, 0): (100.0, 200.0), (0, 1): (10100.0, 200.0)},
            2,
            ((100.0, 200.0), (10.0, 10), 0.0),
        ),
        # 2x1 plate: single column, two wells
        (
            2,
            1,
            {(0, 0): (100.0, 200.0), (1, 0): (100.0, -9800.0)},
            2,
            ((100.0, 200.0), (10, 10.0), 0.0),
        ),
    ],
    ids=["1x1", "1x2-row", "2x1-col"],
)
def test_small_plate_calibration(
    qtbot, rows, cols, calibrated_wells, min_required, expected
) -> None:
    """Test calibration for plates with fewer than 3 wells."""
    wdg = PlateCalibrationWidget()
    qtbot.addWidget(wdg)

    plate = useq.WellPlate(
        rows=rows, columns=cols, well_size=(5, 5), well_spacing=(10, 10)
    )
    wdg.setValue(plate)
    assert wdg._min_wells_required == min_required

    wdg._calibrated_wells = calibrated_wells
    result = wdg._origin_spacing_rotation()
    assert result is not None
    origin, spacing, rotation = result
    exp_origin, exp_spacing, exp_rotation = expected
    assert math.isclose(origin[0], exp_origin[0], abs_tol=1e-3)
    assert math.isclose(origin[1], exp_origin[1], abs_tol=1e-3)
    assert math.isclose(spacing[0], exp_spacing[0], rel_tol=1e-6)
    assert math.isclose(spacing[1], exp_spacing[1], rel_tol=1e-6)
    assert rotation == exp_rotation


@pytest.mark.parametrize(
    ("rows", "cols", "calibrated_wells", "exp_measured_idx"),
    [
        # 1x3 plate: single row
        (
            1,
            3,
            {(0, 0): (0.0, 0.0), (0, 1): (3000.0, 0.0), (0, 2): (6000.0, 0.0)},
            0,  # spacing[0] is measured from data
        ),
        # 3x1 plate: single column (row increases -> y decreases)
        (
            3,
            1,
            {(0, 0): (0.0, 0.0), (1, 0): (0.0, -3000.0), (2, 0): (0.0, -6000.0)},
            1,  # spacing[1] is measured from data
        ),
    ],
    ids=["single-row", "single-column"],
)
def test_collinear_plate_calibration(
    qtbot, rows, cols, calibrated_wells, exp_measured_idx
) -> None:
    """Test calibration for collinear plates (single row or column)."""
    wdg = PlateCalibrationWidget()
    qtbot.addWidget(wdg)

    plate = useq.WellPlate(
        rows=rows, columns=cols, well_size=(2, 2), well_spacing=(3, 3)
    )
    wdg.setValue(plate)

    wdg._calibrated_wells = calibrated_wells
    result = wdg._origin_spacing_rotation()
    assert result is not None
    origin, spacing, rotation = result
    assert origin == (0.0, 0.0)
    assert math.isclose(spacing[exp_measured_idx], 3.0, rel_tol=1e-6)
    assert spacing[1 - exp_measured_idx] == 3  # from plate spec
    assert rotation == 0.0


def test_collinear_plate_with_rotation(qtbot) -> None:
    """Test collinear calibration with a rotated plate."""
    wdg = PlateCalibrationWidget()
    qtbot.addWidget(wdg)

    plate = useq.WellPlate(rows=1, columns=3, well_size=(2, 2), well_spacing=(3, 3))
    wdg.setValue(plate)

    # Calibrate 3 wells in a row with ~5 degree CCW rotation
    # Column axis in world (x, y) = (sp*cos(θ), sp*sin(θ))
    angle_rad = np.deg2rad(5)
    sp = 3000  # 3mm spacing in µm
    dx = sp * np.cos(angle_rad)
    dy = sp * np.sin(angle_rad)
    wdg._calibrated_wells = {
        (0, 0): (0.0, 0.0),
        (0, 1): (dx, dy),
        (0, 2): (2 * dx, 2 * dy),
    }
    result = wdg._origin_spacing_rotation()
    assert result is not None
    origin, spacing, rotation = result
    assert math.isclose(origin[0], 0.0, abs_tol=1e-3)
    assert math.isclose(origin[1], 0.0, abs_tol=1e-3)
    assert math.isclose(spacing[0], 3.0, rel_tol=1e-4)
    assert math.isclose(rotation, 5.0, abs_tol=0.1)


def test_diagonal_collinear_returns_none(qtbot) -> None:
    """Diagonal wells spanning multiple rows and columns trigger the affine fallback.

    When calibrated wells are not all in the same row or column, the code tries
    a full affine fit.  Geometrically collinear (diagonal) points make the
    system rank-deficient, so ``_origin_spacing_rotation`` must return None.
    """
    wdg = PlateCalibrationWidget()
    qtbot.addWidget(wdg)

    plate = useq.WellPlate(rows=4, columns=4, well_size=(5, 5), well_spacing=(9, 9))
    wdg.setValue(plate)

    # Three diagonal wells: different rows *and* different columns, but collinear
    wdg._calibrated_wells = {
        (0, 0): (0.0, 0.0),
        (1, 1): (100.0, 100.0),
        (2, 2): (200.0, 200.0),
    }
    assert wdg._origin_spacing_rotation() is None


def test_coincident_wells_collinear_returns_none(qtbot) -> None:
    """Collinear calibration returns None when the wells are coincident (spacing ~0)."""
    wdg = PlateCalibrationWidget()
    qtbot.addWidget(wdg)

    plate = useq.WellPlate(rows=1, columns=3, well_size=(2, 2), well_spacing=(3, 3))
    wdg.setValue(plate)

    # Two wells at the same world position → measured spacing will be ~0
    wdg._calibrated_wells = {
        (0, 0): (0.0, 0.0),
        (0, 1): (0.0, 0.0),
        (0, 2): (0.0, 0.0),
    }
    assert wdg._origin_spacing_rotation() is None


@pytest.mark.parametrize(
    ("rows", "cols", "calibrated_wells", "is_single_row", "expected_origin"),
    [
        # Row wells not starting at row 0: all in row 2 of a 4x3 plate
        (
            4,
            3,
            {(2, 0): (0.0, 0.0), (2, 1): (3000.0, 0.0), (2, 2): (6000.0, 0.0)},
            True,
            (0.0, 6000.0),  # extrapolated 2 rows "up" (y += 3000 * 2)
        ),
        # Column wells not starting at col 0: all in col 1 of a 3x4 plate
        (
            3,
            4,
            {(0, 1): (0.0, 0.0), (1, 1): (0.0, -3000.0), (2, 1): (0.0, -6000.0)},
            False,
            (-3000.0, 0.0),  # extrapolated 1 column "left" (x -= 3000 * 1)
        ),
    ],
    ids=["row-nonzero-fixed", "col-nonzero-fixed"],
)
def test_collinear_nonzero_fixed_index_extrapolation(
    qtbot,
    rows: int,
    cols: int,
    calibrated_wells: dict,
    is_single_row: bool,
    expected_origin: tuple[float, float],
) -> None:
    """Collinear calibration finds A1 when the fixed row/col index is not 0."""
    wdg = PlateCalibrationWidget()
    qtbot.addWidget(wdg)

    plate = useq.WellPlate(
        rows=rows, columns=cols, well_size=(2, 2), well_spacing=(3, 3)
    )
    wdg.setValue(plate)
    wdg._calibrated_wells = calibrated_wells

    result = wdg._origin_spacing_rotation()
    assert result is not None
    origin, spacing, rotation = result
    assert math.isclose(origin[0], expected_origin[0], abs_tol=1.0)
    assert math.isclose(origin[1], expected_origin[1], abs_tol=1.0)
    assert math.isclose(spacing[0], 3.0, rel_tol=1e-4)
    assert math.isclose(spacing[1], 3.0, rel_tol=1e-4)
    assert rotation == 0.0


@pytest.mark.parametrize("rotation", [-5.0, 5.0])
@pytest.mark.parametrize(
    "indices",
    [
        ((2, 0), (2, 1), (2, 2)),
        ((0, 1), (1, 1), (2, 1)),
        ((0, 0), (1, 0), (0, 1)),
    ],
    ids=["row", "column", "affine"],
)
def test_rotated_plate_calibration_recovers_plan(qtbot, rotation, indices) -> None:
    """Measured well centers must reconstruct the plan that generated them."""
    plate = useq.WellPlate(rows=4, columns=4, well_size=(2, 2), well_spacing=(3, 4))
    plan = useq.WellPlatePlan(plate=plate, a1_center_xy=(120, -350), rotation=rotation)
    positions = plan.all_well_positions
    wdg = PlateCalibrationWidget()
    qtbot.addWidget(wdg)
    wdg.setValue(plate)
    wdg._calibrated_wells = {
        (r, c): (positions[r * plate.columns + c].x, positions[r * plate.columns + c].y)
        for r, c in indices
    }

    result = wdg._origin_spacing_rotation()
    assert result is not None
    origin, spacing, fitted_rotation = result
    assert origin == pytest.approx(plan.a1_center_xy, abs=1e-3)
    assert spacing == pytest.approx(plate.well_spacing)
    assert fitted_rotation == pytest.approx(rotation)


@pytest.mark.parametrize(
    "indices",
    [((0, 0), (0, 1), (1, 0), (1, 1)), ((1, 0), (1, 1), (1, 2))],
    ids=["block", "row"],
)
def test_calibration_fits_a1_at_nominal_spacing(qtbot, indices) -> None:
    """A1/rotation are fitted at the spacing the plan uses; spacing is reported."""
    plate = useq.WellPlate(rows=3, columns=3, well_size=6, well_spacing=9)
    truth = useq.WellPlatePlan(plate=plate, a1_center_xy=(100, 200), rotation=0.5)
    positions = truth.all_well_positions
    centers = {
        (r, c): (positions[r * 3 + c].x, positions[r * 3 + c].y) for r, c in indices
    }
    # one well 100 µm off: a free-spacing fit moved A1, and so every well
    x, y = centers[indices[-1]]
    centers[indices[-1]] = (x + 100, y)
    wdg = PlateCalibrationWidget()
    qtbot.addWidget(wdg)
    wdg.setValue(plate)
    wdg._calibrated_wells = centers

    result = wdg._origin_spacing_rotation()
    assert result is not None
    origin, spacing, rotation = result
    assert spacing[0] > 9.02  # the measured spacing still shows the outlier
    plan = useq.WellPlatePlan(plate=plate, a1_center_xy=origin, rotation=rotation)
    fitted = plan.all_well_positions
    residuals = np.array(
        [
            (fitted[r * 3 + c].x - x, fitted[r * 3 + c].y - y)
            for (r, c), (x, y) in centers.items()
        ]
    )
    # least squares at the plan's spacing: the residuals balance out
    assert np.abs(residuals.sum(axis=0)).max() < 1
    assert np.hypot(*residuals.T).max() < 100 * (1 - 1 / len(indices)) + 1


def test_single_well_calibration_places_a1_from_well_index(qtbot) -> None:
    """One calibrated well that is not A1 still gives A1 at the nominal spacing."""
    plate = useq.WellPlate.from_str("96-well")
    wdg = PlateCalibrationWidget()
    qtbot.addWidget(wdg)
    wdg.setValue(plate)
    wdg._min_wells_required = 1  # only a 1x1 plate allows it, A1 being its only well
    wdg._calibrated_wells = {(2, 3): (1000.0, 2000.0)}

    result = wdg._origin_spacing_rotation()
    assert result is not None
    origin, spacing, rotation = result
    sx, sy = plate.well_spacing
    assert origin == (1000.0 - 3 * sx * 1000, 2000.0 + 2 * sy * 1000)
    assert spacing == plate.well_spacing
    assert rotation == 0.0
    plan = useq.WellPlatePlan(plate=plate, a1_center_xy=origin, rotation=rotation)
    well = plan.all_well_positions[2 * plate.columns + 3]
    assert (well.x, well.y) == pytest.approx((1000.0, 2000.0))


def test_fit_plate_pose_rejects_coincident_wells() -> None:
    """A single well index cannot set a rotation."""
    with pytest.raises(ValueError, match="coincident"):
        fit_plate_pose({(1, 1): (0.0, 0.0)}, (9.0, 9.0))
