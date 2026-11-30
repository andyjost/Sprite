module Free298 where

freeValue :: Data a => a
freeValue = x where x free
