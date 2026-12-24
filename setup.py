from setuptools import setup, find_namespace_packages


setup(
    name='auto-process-nanopore',
    version='0.2.0',
    packages=find_namespace_packages(include=['auto_process_nanopore*']),
    entry_points={
        "console_scripts": [
            "auto-process-nanopore = auto_process_nanopore.__main__:main",
        ]
    },
    scripts=[],
    python_requires='>=3.12',
    install_requires=[
        'requests~=2.32',
        'jinja2~=3.1',
    ],
    package_data={
        "auto_process_nanopore": ["templates/*.html"],
    },
    include_package_data=True,
    description='Automated processing of raw Oxford Nanopore Sequence data.',
    url='https://github.com/BCCDC-PHL/auto-process-nanopore',
    author='Dan Fornika',
    author_email='dan.fornika@bccdc.ca',

    keywords=[],
    zip_safe=False
)
