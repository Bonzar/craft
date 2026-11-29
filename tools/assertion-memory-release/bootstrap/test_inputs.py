import unittest
from inputs import validate

def fixture(prefix,port):
    return dict(base_config_ref=f'/run/managed/{prefix}/base.json',
                visual_config_ref=f'/run/managed/{prefix}/visual.json',
                base_state_dir=f'/state/{prefix}/base', visual_state_dir=f'/state/{prefix}/visual',
                base_bind=f'127.0.0.1:{port}', visual_bind=f'127.0.0.1:{port+1}',
                base_upstream=f'http://127.0.0.1:{port}', public_origin=f'https://{prefix}.example.invalid')

class BootstrapInputs(unittest.TestCase):
    def test_same_shape_distinct_destinations(self):
        for inputs in (fixture('one',8080),fixture('two',9080)):
            self.assertEqual(validate(inputs),inputs)

    def test_wrong_destination_or_unmanaged_shape_fails(self):
        expected=fixture('one',8080)
        for edit in (
            {'base_upstream':fixture('two',9080)['base_upstream']},
            {'base_config_ref':'/run/../config'},
            {'visual_state_dir':expected['base_state_dir']},
            {'public_origin':'http://one.example.invalid'},
            {'public_origin':'https://user@one.example.invalid'},
            {'feature_flags':'test-only'},
        ):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                validate(expected | edit)
