import unittest
import torch
from __init__ import RailSeamlessTile


class SeamlessTileTests(unittest.TestCase):
    def test_periodic_edges_preserve_centres_shape_and_batch(self):
        image = torch.rand(2, 64, 96, 3)
        result, = RailSeamlessTile().tile(image, True)
        self.assertEqual(result.shape, image.shape)
        self.assertTrue(torch.equal(result[:, :, 0], result[:, :, -1]))
        self.assertTrue(torch.equal(result[:, 0], result[:, -1]))
        self.assertTrue(torch.equal(result[:, 10:-10, 10:-10], image[:, 10:-10, 10:-10]))
        self.assertTrue(bool(torch.isfinite(result).all()))

    def test_disabled_is_exact_passthrough(self):
        image = torch.rand(1, 32, 32, 3)
        self.assertIs(RailSeamlessTile().tile(image, False)[0], image)

    def test_rejects_invalid_images(self):
        with self.assertRaises(ValueError):
            RailSeamlessTile().tile(torch.zeros(1, 8, 8, 3), True)


if __name__ == '__main__':
    unittest.main()
