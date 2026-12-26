# Installation Instructions for MetForce

Below are the detailed instructions for installing and running MetForce.

## Requirements

- [uv](https://docs.astral.sh/uv/getting-started/installation/) or [Miniconda](https://docs.conda.io/en/latest/miniconda.html)

MetForce needs Python 3.12 or newer. Both ways below bring their own.

## Step 1: Clone the Repository

First, clone the repository to your local machine using git:

```bash
git clone https://github.com/clockwork85/metforce.git
```

Then navigate into the repository:

```bash
cd metforce
```

## Step 2: Create the Environment and Install the Packages

With uv, on Linux or macOS:

```bash
uv venv --python 3.12
source .venv/bin/activate
uv pip install -e .
```

With conda:

```bash
conda env create -f environment.yml
conda activate metforce
pip install -e .
```

This installs MetForce from this folder, with the packages in `requirements.txt`.

In a new terminal, activate the environment again before you run MetForce.

After a `git pull`, run the `install -e .` line that you used again. It adds packages that a new version needs.

## Step 3: Check the Installation

```bash
python metforce.py --help
```

This prints the options. An error that names a missing module means that the environment is not active or that Step 2 did not finish.

To run the tests, install two more packages with `uv pip install pytest pytest-mock` or `pip install pytest pytest-mock`. Then run `python -m pytest`.

## Step 4: Log In for NLDAS-2

NLDAS-2 needs a free [NASA Earthdata account](https://urs.earthdata.nasa.gov/). Without a login on this computer, MetForce asks for the user name and password when it downloads. To store them, put this line in the file `~/.netrc`:

```
machine urs.earthdata.nasa.gov login YOUR_NAME password YOUR_PASSWORD
```

Then make sure that only you can read it. Otherwise it may be ignored:

```bash
chmod 600 ~/.netrc
```

HRRR, weather station files and calculated values need no account.

## Usage
See the [README.md](README.md) file for usage instructions.
