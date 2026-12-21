assert(robot.GetState()=="ERROR_STATE")
robot.ResetFault()
assert(robot.IsDisabled() and robot.GetState()=="IDLE")
