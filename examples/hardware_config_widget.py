from pymmcore_plus import CMMCorePlus
from qtpy.QtWidgets import QApplication

from pymmcore_widgets import HardwareConfigWidget

app = QApplication([])

# nothing is loaded: add devices to this core, or load a configuration file
mmc = CMMCorePlus.instance()

wdg = HardwareConfigWidget(mmcore=mmc)
wdg.resize(1400, 800)
wdg.show()

app.exec()
