from setuptools import setup, find_packages

setup(
    packages=find_packages(include=['tile_view_plugin', 'tile_view_plugin.*']),
    package_data={
        'tile_view_plugin': [
            'templates/**/*',
            'static/**/*',
        ]
    },
    include_package_data=True,
)
