while(<>){
	s/\s+$//;
	$mesh{$_}=1;
}
print "append tmp poly all\n";
foreach $key (sort(keys(%mesh))){
	print "&if [ exists ../smesh/s$key/tochi -cov ] &then ../smesh/s$key/tochi\n";
}
print "end\n";
