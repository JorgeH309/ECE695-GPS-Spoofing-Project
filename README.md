# ECE 69500 Hardware-Software Security Semester Project: GPS Spoofing

We will use a HackRF One to spoof GPS signals.

# Tool Setup
The following commands are meant for MacOS. Follow the instructions to set up the required dependencies to run our project scripts.

Install the Hack RF Tools software package that provides commandline-utilities.

```sh
brew install hackrf
```

Run the following using pip to install a Cython wrapper for the HackRF.
```sh
python3 -m pip install python_hackrf
```

The GPS-SDR-SIM open-source tool is used to generated a binary file of 8-bit IQ samples based on a given CSV file of latitude, longitude, altitude coordinates. The GNSS-SDR open-source tool is used to verify the IQ binary files, output on the terminal the coordinates it is receiving. The /Executables folder contains the executables to run these two pieces of software without needing to downloading the entire repository and its dependencies.

The satellite ephemeris data binary file contains a days worth of GPS satellite position and velocity data, which is used by GPS-SDR-SIM to compute the simulated GPS signals received at a given coordinate on Earth.

Once you have a CSV with coordinates you want to generate IQ samples for and begin delivering on the HackRF, run the following command:
```sh
python3 full_tx_pipeline.py CSV_FILE_PATH
```

The IQ binary file will be generated, and you will be prompted on whether you want to transfer those IQ samples to the HackRF for transmission. 

# Debugging IQ Files

You can place the IQ samples binary file into the /IQFiles directory. In the gnss-rx.conf file in the /Executables folder, change the SignalSource.filename parameter to the name of the IQ binary file. GNSS-SDR is an open-source tool that takes in GPS signals in an IQ file and processes them to determine the receiving device's location. GNSS-SDR will use the the gnss-rx.conf file, and can be executed by running the following commands:
```sh
cd Executables/
./gnss-sdr --config_file=./gnss-rx.conf
```

Tool logs and coordinates will begin to display on the terminal.

# Interfacing with Paper's Algorithm
`route_to_motion.py` connects `location_spoof.py` (Algorithm 1 of the source paper — Zeng et al., HotMobile '17, see Resources) to the transmit pipeline so coordinates no longer have to be built by hand.

`location_spoof.attack()` returns `AttackResult`s whose `ghost_route`/`victim_route` are node paths in the graph's **projected UTM CRS** (meters). gps-sdr-sim's `-x` flag wants a headerless **10 Hz lat/lon/alt** CSV (same format as the files in `/CoordinateFIles`). `route_to_motion.py` bridges them: it follows the **ghost** route's road polyline (the track the receiver must report for the nav app to issue the diverting turns), resamples it to a constant ground speed, inverse-projects to WGS84, and writes the motion CSV. It auto-fits the speed if a route would exceed gps-sdr-sim's ~300 s dynamic cap.

Run the attack and export a motion file in one step:
```sh
python3 route_to_motion.py --live --loc-ac 40.4259 -86.9081 --dest 40.4350 -86.9000 -o CoordinateFIles/spoof_route.csv
```
Or, if `attack()` output is produced elsewhere, pickle `(G, result)` and convert:
```sh
python3 route_to_motion.py --pickle result.pkl -o CoordinateFIles/spoof_route.csv
```
Useful flags: `--which ghost|victim` (default `ghost`), `--speed` m/s (default 12), `--index` (which attack option), `--raw` (dump the route's raw waypoints to a headered CSV for inspection — sparse and untimed, **not** a motion file; do not pass it to `full_tx_pipeline.py`). Then feed the motion CSV to the transmit pipeline:
```sh
python3 full_tx_pipeline.py CoordinateFIles/spoof_route.csv
```
`full_tx_pipeline.py` now reads the motion file via gps-sdr-sim `-x` (duration taken from the file) instead of a static location. To do it manually instead, decide on a spoofed route, place lat/lon/alt rows into a CSV in the `/CoordinateFIles` format, and pass it to `full_tx_pipeline.py`.

# Resources
Source paper (Algorithm 1): Kexiong Curtis Zeng, Yuanchao Shu, Shinan Liu, Yanzhi Dou, and Yaling Yang. "A Practical GPS Location Spoofing Attack in Road Navigation Scenario." Proceedings of the 18th International Workshop on Mobile Computing Systems and Applications (HotMobile '17), 2017, pp. 85-90. https://dl.acm.org/doi/abs/10.1145/3032970.3032983

Hack RF One: https://greatscottgadgets.com/hackrf/one/

HackRF One Hardware and Software Repo: https://github.com/greatscottgadgets/hackrf

HackRF Documentation: https://hackrf.readthedocs.io/en/latest/index.html

Cython wrapper for HackRF: https://github.com/GvozdevLeonid/python_hackrf

Using HackRF One with Python API: https://pysdr.org/content/hackrf

Paper using GPS-SDR-SIM: https://ieeexplore.ieee.org/document/11031326

GPS-SDR-SIM Repo and Instructions: https://github.com/osqzss/gps-sdr-sim/tree/master

Instructions to download dependencies for GNSS-SDR: https://github.com/gnss-sdr/gnss-sdr#homebrew

Instructions to seting up GNSS-SDR by cloning repo: https://gnss-sdr.org/build-and-install/
