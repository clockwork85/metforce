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

With uv:

```bash
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt
```

With conda:

```bash
conda env create -f environment.yml
conda activate metforce
pip install -r requirements.txt
```

In a new terminal, activate the environment again before you run MetForce.

After a `git pull`, repeat the last command. It adds packages that a new version needs.

## Step 3: Check the Installation

```bash
python metforce.py --help
```

This prints the options. An error that names a missing module means that the environment is not active or that Step 2 did not finish.

To run the tests, also install `pytest` and `pytest-mock`, then run `python -m pytest`.

## Usage
See the [README.md](README.md) file for usage instructions.
