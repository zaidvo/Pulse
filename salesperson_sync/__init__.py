from . import controllers
from . import models


def post_init_hook(env):
    models.hr_employee.initialize_employees(env.cr)
