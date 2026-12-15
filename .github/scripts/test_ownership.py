import unittest
from unittest.mock import patch
import issue_ownership as owners


class OwnershipTests(unittest.TestCase):
    def item(self, login, assigned=()):
        return dict(repository={'name':'ORISO-Frontend'}, number=7,
                    author={'login':login}, assignees={'nodes':[{'login':s} for s in assigned]})

    @patch.object(owners, 'rest')
    def test_existing_owner_and_unknown_creator(self, rest):
        for login in ('visitor', 'kiodreambau', 'Storypapst'):
            owners.route(self.item(login,['Storypapst']), False)
        owners.route(self.item('Shirloin'), True)
        rest.assert_not_called()

    @patch.object(owners, 'rest')
    def test_kio_additive(self, rest):
        rest.return_value = {'assignees':[{'login':'Storypapst'},{'login':'shazia-k'}]}
        owners.route(self.item('kiodreambau',['shazia-k']), False)
        self.assertEqual(rest.call_args.args[-1], {'assignees':['Storypapst']})

    @patch.object(owners, 'rest', return_value={'assignees':[]})
    def test_silent_denial_fails(self, rest):
        with self.assertRaises(RuntimeError):
            owners.route(self.item('shazia-k'),False)
